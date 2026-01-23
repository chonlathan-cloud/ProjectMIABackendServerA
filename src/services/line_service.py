"""
LINE Bot service for webhook handling, signature validation, and messaging.
Handles customer management and message processing.
"""
import hashlib
import hmac
import base64
from typing import Optional, Dict, Any
from datetime import datetime
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from linebot.v3 import WebhookHandler
from linebot.v3.messaging import (
    Configuration,
    ApiClient,
    MessagingApi,
    ReplyMessageRequest,
    TextMessage,
    PushMessageRequest
)
from linebot.v3.webhooks import (
    MessageEvent,
    TextMessageContent,
    FollowEvent,
    UnfollowEvent
)
from linebot.v3.exceptions import InvalidSignatureError

from src.models import Shop, Customer, ChatEvent
from src.config import settings
from src.services.pubsub_publisher import get_pubsub_publisher
from src.services.ai_handler import get_ai_handler
from src.utils.logger import setup_logger, log_with_context

logger = setup_logger(__name__, settings.log_level)


class LineService:
    """Service for LINE Bot operations."""
    
    def __init__(self):
        """Initialize LINE service."""
        self.pubsub = get_pubsub_publisher()
        self.ai_handler = get_ai_handler()
        logger.info("LINE service initialized")
    
    async def find_shop_by_destination(
        self,
        session: AsyncSession,
        destination: str
    ) -> Optional[Shop]:
        """
        Find shop by LINE bot destination (bot user ID).
        
        Args:
            session: Database session
            destination: LINE bot user ID from webhook
        
        Returns:
            Shop object if found, None otherwise
        """
        # Query shops where line_config.botBasicId matches destination
        query = select(Shop)
        result = await session.execute(query)
        shops = result.scalars().all()
        
        for shop in shops:
            if not shop.line_config:
                continue 
            # ✅ แก้ไขตรงนี้: เช็คทั้ง "botBasicId" และ "lineUserId" เพื่อความชัวร์
            config_id = shop.line_config.get("botBasicId") or shop.line_config.get("lineUserId")
            
            if config_id == destination:
                return shop
        return None
    
    def validate_signature(
        self,
        body: bytes,
        signature: str,
        channel_secret: str
    ) -> bool:
        """
        Validate LINE webhook signature.
        
        Args:
            body: Request body as bytes
            signature: X-Line-Signature header value
            channel_secret: LINE channel secret
        
        Returns:
            True if signature is valid, False otherwise
        """
        hash_digest = hmac.new(
            channel_secret.encode('utf-8'),
            body,
            hashlib.sha256
        ).digest()
        
        expected_signature = base64.b64encode(hash_digest).decode('utf-8')
        
        return hmac.compare_digest(signature, expected_signature)
    
    async def upsert_customer(
        self,
        session: AsyncSession,
        shop_id: str,
        line_user_id: str,
        channel_access_token: str
    ) -> Customer:
        """
        Upsert customer record and update profile from LINE API.
        
        Args:
            session: Database session
            shop_id: Shop identifier
            line_user_id: LINE user ID
            channel_access_token: LINE channel access token
        
        Returns:
            Customer object
        """
        # Check if customer exists
        query = (
            select(Customer)
            .where(Customer.shop_id == shop_id)
            .where(Customer.line_user_id == line_user_id)
        )
        result = await session.execute(query)
        customer = result.scalar_one_or_none()
        
        if customer:
            # Update last active time
            customer.last_active_at = datetime.utcnow()
            session.add(customer)
            await session.commit()
            await session.refresh(customer)
            
            log_with_context(
                logger,
                "info",
                "Updated existing customer",
                shop_id=shop_id,
                customer_id=customer.customer_id
            )
        else:
            # Fetch profile from LINE API
            try:
                configuration = Configuration(access_token=channel_access_token)
                async with ApiClient(configuration) as api_client:
                    line_api = MessagingApi(api_client)
                    profile = line_api.get_profile(line_user_id)
                    
                    display_name = profile.display_name
                    picture_url = profile.picture_url
            except Exception as e:
                logger.warning(f"Failed to fetch LINE profile: {str(e)}")
                display_name = "Unknown"
                picture_url = None
            
            # Create new customer
            customer = Customer(
                shop_id=shop_id,
                line_user_id=line_user_id,
                display_name=display_name,
                picture_url=picture_url,
                last_active_at=datetime.utcnow()
            )
            session.add(customer)
            await session.commit()
            await session.refresh(customer)
            
            log_with_context(
                logger,
                "info",
                "Created new customer",
                shop_id=shop_id,
                customer_id=customer.customer_id,
                display_name=display_name
            )
        
        return customer
    
    async def save_chat_event(
        self,
        session: AsyncSession,
        shop_id: str,
        customer_id: str,
        role: str,
        content: str
    ) -> ChatEvent:
        """
        Save chat event to database.
        
        Args:
            session: Database session
            shop_id: Shop identifier
            customer_id: Customer identifier
            role: Message role ('user' or 'assistant')
            content: Message content
        
        Returns:
            ChatEvent object
        """
        event = ChatEvent(
            shop_id=shop_id,
            customer_id=customer_id,
            role=role,
            content=content
        )
        session.add(event)
        await session.commit()
        await session.refresh(event)
        
        log_with_context(
            logger,
            "info",
            "Saved chat event",
            shop_id=shop_id,
            customer_id=customer_id,
            role=role,
            event_id=event.event_id
        )
        
        return event
    
    async def send_reply(
        self,
        channel_access_token: str,
        reply_token: str,
        message: str
    ):
        """
        Send reply message to LINE user.
        
        Args:
            channel_access_token: LINE channel access token
            reply_token: Reply token from webhook event
            message: Message text to send
        """
        try:
            configuration = Configuration(access_token=channel_access_token)
            async with ApiClient(configuration) as api_client:
                line_api = MessagingApi(api_client)
                line_api.reply_message(
                    ReplyMessageRequest(
                        reply_token=reply_token,
                        messages=[TextMessage(text=message)]
                    )
                )
            
            logger.info("Sent reply message to LINE")
            
        except Exception as e:
            logger.error(f"Failed to send LINE reply: {str(e)}")
            raise
    
    async def process_message_event(
        self,
        session: AsyncSession,
        shop: Shop,
        event_data: Dict[str, Any]
    ):
        """
        Process incoming message event in background.
        
        Args:
            session: Database session
            shop: Shop object
            event_data: Parsed event data from LINE webhook
        """
        try:
            # Extract event details
            line_user_id = event_data["source"]["userId"]
            message_text = event_data["message"]["text"]
            reply_token = event_data["replyToken"]
            
            # Get LINE credentials
            channel_access_token = shop.line_config.get("channelAccessToken")
            
            log_with_context(
                logger,
                "info",
                "Processing message event",
                shop_id=shop.shop_id,
                line_user_id=line_user_id,
                message=message_text[:50]
            )
            
            # Step 1: Upsert customer
            customer = await self.upsert_customer(
                session,
                shop.shop_id,
                line_user_id,
                channel_access_token
            )
            
            # Step 2: Save user message
            user_event = await self.save_chat_event(
                session,
                shop.shop_id,
                customer.customer_id,
                "user",
                message_text
            )
            
            # Step 3: Publish to Pub/Sub for Server B
            await self.pubsub.publish_chat_event(
                shop.shop_id,
                customer.customer_id,
                "user",
                message_text,
                user_event.event_id
            )
            
            # Step 4: Check if AI is enabled
            ai_enabled = shop.ai_settings and shop.ai_settings.get("enabled", False)
            
            if ai_enabled:
                # Generate AI reply
                reply_text = await self.ai_handler.generate_reply(
                    session,
                    shop,
                    customer.customer_id,
                    message_text
                )
                
                # Send reply to LINE
                await self.send_reply(
                    channel_access_token,
                    reply_token,
                    reply_text
                )
                
                # Save assistant message
                assistant_event = await self.save_chat_event(
                    session,
                    shop.shop_id,
                    customer.customer_id,
                    "assistant",
                    reply_text
                )
                
                # Publish assistant message to Pub/Sub
                await self.pubsub.publish_chat_event(
                    shop.shop_id,
                    customer.customer_id,
                    "assistant",
                    reply_text,
                    assistant_event.event_id
                )
                
                log_with_context(
                    logger,
                    "info",
                    "AI reply sent successfully",
                    shop_id=shop.shop_id,
                    customer_id=customer.customer_id
                )
            else:
                logger.info(f"AI disabled for shop {shop.shop_id}, skipping auto-reply")
            
        except Exception as e:
            log_with_context(
                logger,
                "error",
                f"Error processing message event: {str(e)}",
                shop_id=shop.shop_id,
                error=str(e)
            )


# Global service instance
_line_service: Optional[LineService] = None


def get_line_service() -> LineService:
    """Get or create the global LINE service instance."""
    global _line_service
    if _line_service is None:
        _line_service = LineService()
    return _line_service
