"""
LINE Bot service for webhook handling, signature validation, and messaging.
Handles customer management and message processing.
"""
import hashlib
import hmac
import base64
import re
import uuid
import urllib.parse
from typing import Optional, Dict, Any, List, Tuple
from datetime import datetime, timedelta, timezone
import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from linebot.v3.messaging import (
    Configuration,
    ApiClient,
    MessagingApi,
    ReplyMessageRequest,
    TextMessage,
    FlexMessage,
    FlexBubble,
    FlexBox,
    FlexText,
    FlexButton,
    FlexImage,
    PostbackAction,
    URIAction,
    MessagingApiBlob,
)

from google.cloud import storage

from src.models import Shop, Customer, ChatEvent, Product, OnboardingSession
from src.config import settings
from src.services.pubsub_publisher import get_pubsub_publisher
from src.services.ai_handler import get_ai_handler
from src.utils.logger import setup_logger, log_with_context

logger = setup_logger(__name__, settings.log_level)


class LineService:
    """Service for LINE Bot operations."""

    ZONE1_FIELDS = [
        ("full_name", "กรุณาใส่ชื่อ นามสกุล ของคุณค่ะ"),
        ("contact_phone", "ขอเบอร์ติดต่อด้วยค่ะ?"),
        ("promptpay_id", "ใส่หมายเลขพร้อมเพลย์สำหรับการรับเงินค่ะ? (เบอร์โทรศัพท์หรือหมายเลขบัตรประชาชน)"),
        ("shop_name", "ร้านค้าชื่ออะไรคะ?"),
        ("first_product", "เรามาเพิ่มสินค้ากันเลยนะคะ…ชื่อสินค้าและราคาค่ะ"),
        ("first_product_images", "ถ้ามีรูปสินค้า ส่งรูปได้เลยค่ะ หรือพิมพ์ “ข้าม” เพื่อไปต่อ"),
    ]

    ZONE2_FIELDS = [
        ("product_details", "อยากเพิ่มรายละเอียดสินค้าไหมคะ? ถ้าไม่สะดวกพิมพ์ “ข้าม”"),
        ("product_updates", "ต้องการเพิ่ม/ลด/แก้ไขสินค้าไหมคะ? ถ้ามีให้พิมพ์รายละเอียดได้เลยค่ะ"),
        ("faq", "มีคำถาม/คำตอบที่ลูกค้าถามบ่อยไหมคะ?"),
        ("promotion", "ตอนนี้มีโปรโมชั่นอะไรไหมคะ?"),
        ("about_business", "บอกเกี่ยวกับธุรกิจของคุณหน่อยค่ะ (ขายอะไร? เปิดมานานยัง?)"),
        ("payment_extra", "มีช่องทางรับเงินเพิ่มเติมไหมคะ? เช่น ภาพ QR / เลขบัญชี"),
        ("opening_hours", "เปิดร้านเวลาไหนบ้างคะ?"),
        ("has_storefront", "มีหน้าร้านไหมคะ? ถ้ามีช่วยแชร์โลเคชันร้าน หรือพิมพ์ที่อยู่สั้นๆ ได้เลยค่ะ (ถ้าไม่มีพิมพ์ “ไม่มี”)"),
        ("images", "ต้องการอัปโหลดรูปภาพไหมคะ? ถ้ายังไม่พร้อมพิมพ์ “ข้าม”"),
    ]

    def __init__(self):
        """Initialize LINE service."""
        self.pubsub = get_pubsub_publisher()
        self.ai_handler = get_ai_handler()
        self.storage_client = storage.Client(project=settings.google_cloud_project)
        logger.info("LINE service initialized")

    def _normalize_digits(self, text: str) -> str:
        return re.sub(r"\D", "", text or "")

    def _slugify(self, text: str) -> str:
        value = (text or "").strip().lower()
        value = re.sub(r"[^a-z0-9ก-๙]+", "-", value)
        return value.strip("-") or "shop"

    def _get_zone1_question(self, step: int) -> str:
        index = max(1, min(step, len(self.ZONE1_FIELDS))) - 1
        return self.ZONE1_FIELDS[index][1]

    def _get_zone2_question(self, step: int) -> str:
        index = max(1, min(step, len(self.ZONE2_FIELDS))) - 1
        return self.ZONE2_FIELDS[index][1]

    async def _get_onboarding_question(
        self,
        shop: Shop,
        zone: int,
        step: int,
        collected: Dict[str, Any],
        last_message: Optional[str] = None,
        field_key: Optional[str] = None
    ) -> str:
        if zone == 2:
            fallback = self._get_zone2_question(step)
            target_key = field_key or self.ZONE2_FIELDS[step - 1][0]
        else:
            fallback = self._get_zone1_question(step)
            target_key = field_key or self.ZONE1_FIELDS[step - 1][0]

        if not self._onboarding_ai_enabled(shop):
            return fallback

        question = await self.ai_handler.generate_onboarding_question(
            zone=zone,
            target_field=target_key,
            collected=collected,
            last_user_message=last_message
        )

        return question.strip() if question else fallback

    def _parse_product(self, text: str) -> Optional[Dict[str, Any]]:
        if not text:
            return None

        cleaned = text.replace(",", "").strip()
        numbers = re.findall(r"\d+(?:\.\d+)?", cleaned)
        if not numbers:
            return None

        price_str = numbers[-1]
        try:
            price = float(price_str)
        except ValueError:
            return None

        name = cleaned.replace(price_str, "")
        name = re.sub(r"(ราคา|บาท)", "", name).strip(" -:–—")
        if not name:
            return None

        return {"name": name.strip(), "price": price}

    def _validate_zone1_answer(
        self,
        step: int,
        text: str,
        collected: Dict[str, Any]
    ) -> Tuple[bool, Any, Optional[str]]:
        if step == 1:
            parts = [p for p in (text or "").strip().split(" ") if p]
            if len(parts) < 2:
                return False, None, "ขอชื่อและนามสกุลให้ครบหน่อยค่ะ"
            return True, " ".join(parts), None

        if step == 2:
            digits = self._normalize_digits(text)
            if len(digits) != 10:
                return False, None, "รูปแบบเบอร์มือถือไม่ถูกต้อง กรุณาใส่ 10 หลักค่ะ"
            return True, digits, None

        if step == 3:
            if any(keyword in (text or "") for keyword in ["เบอร์เดิม", "เบอร์นี้", "เหมือนเดิม"]):
                phone = collected.get("contact_phone")
                if phone:
                    return True, phone, None
            digits = self._normalize_digits(text)
            if len(digits) not in (10, 13):
                return False, None, "กรุณาใส่เบอร์โทร 10 หลัก หรือเลขบัตรประชาชน 13 หลักค่ะ"
            return True, digits, None

        if step == 4:
            value = (text or "").strip()
            if not value:
                return False, None, "กรุณาใส่ชื่อร้านค้าด้วยค่ะ"
            return True, value, None

        if step == 5:
            product = self._parse_product(text or "")
            if not product:
                return False, None, "กรุณาพิมพ์ชื่อสินค้าและราคา เช่น “เสื้อยืด 290”"
            return True, product, None

        if step == 6:
            if (text or "").strip() in {"ข้าม", "skip", "ไม่สะดวก", "ถัดไป"}:
                return True, [], None
            return False, None, "ถ้าต้องการส่งรูป กรุณาส่งรูปภาพ หรือพิมพ์ “ข้าม”"

        return False, None, "ข้อมูลไม่ถูกต้อง"

    async def _get_onboarding_session(
        self,
        session: AsyncSession,
        shop_id: str,
        line_user_id: str
    ) -> Optional[OnboardingSession]:
        statement = (
            select(OnboardingSession)
            .where(OnboardingSession.shop_id == shop_id)
            .where(OnboardingSession.line_user_id == line_user_id)
            .order_by(OnboardingSession.created_at.desc())
        )
        result = await session.execute(statement)
        return result.scalars().first()

    async def _create_onboarding_session(
        self,
        session: AsyncSession,
        shop_id: str,
        line_user_id: str
    ) -> OnboardingSession:
        onboarding = OnboardingSession(
            shop_id=shop_id,
            line_user_id=line_user_id,
            status="zone1_collecting",
            zone=1,
            current_step=1,
            collected_data={}
        )
        session.add(onboarding)
        await session.commit()
        await session.refresh(onboarding)
        return onboarding

    async def _save_onboarding_session(
        self,
        session: AsyncSession,
        onboarding: OnboardingSession
    ) -> None:
        onboarding.updated_at = datetime.utcnow()
        session.add(onboarding)
        await session.commit()
        await session.refresh(onboarding)

    async def _send_reply_messages(
        self,
        channel_access_token: str,
        reply_token: str,
        messages: List[Any]
    ) -> None:
        configuration = Configuration(access_token=channel_access_token)
        with ApiClient(configuration) as api_client:
            line_api = MessagingApi(api_client)
            line_api.reply_message(
                ReplyMessageRequest(
                    reply_token=reply_token,
                    messages=messages
                )
            )

    def _download_line_message_content(
        self,
        channel_access_token: str,
        message_id: str
    ) -> Optional[bytes]:
        try:
            configuration = Configuration(access_token=channel_access_token)
            with ApiClient(configuration) as api_client:
                blob_api = MessagingApiBlob(api_client)
                content = blob_api.get_message_content(message_id)
            return bytes(content) if content else None
        except Exception as e:
            logger.error(f"Failed to download LINE message content: {str(e)}")
            return None

    def _upload_image_to_gcs(
        self,
        image_bytes: bytes,
        object_name: str,
        content_type: str = "image/jpeg"
    ) -> Optional[str]:
        try:
            bucket = self.storage_client.bucket(settings.gcs_bucket_name)
            blob = bucket.blob(object_name)
            blob.upload_from_string(image_bytes, content_type=content_type)
            return blob.public_url
        except Exception as e:
            logger.error(f"Failed to upload image to GCS: {str(e)}")
            return None

    def _build_zone1_summary_flex(self, collected: Dict[str, Any]) -> FlexMessage:
        product = collected.get("first_product") or {}
        product_text = (
            f"{product.get('name', '-') } - {product.get('price', '-')}"
            if product else "-"
        )
        body = FlexBox(
            layout="vertical",
            spacing="sm",
            contents=[
                FlexText(text="สรุปข้อมูล", weight="bold", size="md"),
                FlexText(text=f"ชื่อ-นามสกุล: {collected.get('full_name', '-')}", size="sm"),
                FlexText(text=f"เบอร์มือถือ: {collected.get('contact_phone', '-')}", size="sm"),
                FlexText(text=f"พร้อมเพลย์: {collected.get('promptpay_id', '-')}", size="sm"),
                FlexText(text=f"ชื่อร้าน: {collected.get('shop_name', '-')}", size="sm"),
                FlexText(text=f"สินค้าแรก: {product_text}", size="sm"),
            ],
        )

        footer = FlexBox(
            layout="vertical",
            spacing="sm",
            contents=[
                FlexButton(
                    style="primary",
                    color="#2DBE60",
                    action=PostbackAction(label="ยืนยัน", data="intake:confirm"),
                ),
                FlexButton(
                    style="secondary",
                    action=PostbackAction(label="แก้ไขข้อมูล", data="intake:edit"),
                ),
            ],
        )

        bubble = FlexBubble(body=body, footer=footer)
        return FlexMessage(alt_text="สรุปข้อมูล Zone1", contents=bubble)

    def _build_zone1_edit_flex(self) -> FlexMessage:
        body = FlexBox(
            layout="vertical",
            spacing="sm",
            contents=[FlexText(text="เลือกข้อมูลที่ต้องการแก้ไข", weight="bold", size="md")],
        )

        footer = FlexBox(
            layout="vertical",
            spacing="sm",
            contents=[
                FlexButton(action=PostbackAction(label="ชื่อ-นามสกุล", data="intake:edit:full_name")),
                FlexButton(action=PostbackAction(label="เบอร์มือถือ", data="intake:edit:contact_phone")),
                FlexButton(action=PostbackAction(label="พร้อมเพลย์", data="intake:edit:promptpay_id")),
                FlexButton(action=PostbackAction(label="ชื่อร้าน", data="intake:edit:shop_name")),
                FlexButton(action=PostbackAction(label="สินค้าแรก", data="intake:edit:first_product")),
            ],
        )

        bubble = FlexBubble(body=body, footer=footer)
        return FlexMessage(alt_text="แก้ไขข้อมูล Zone1", contents=bubble)

    def _build_web_login_url(self, base_url: str, token: str) -> str:
        parsed = urllib.parse.urlparse(base_url)
        query = urllib.parse.parse_qs(parsed.query)
        query["t"] = [token]
        new_query = urllib.parse.urlencode(query, doseq=True)
        return urllib.parse.urlunparse(parsed._replace(query=new_query))

    def _create_signed_login_token(self, shop_id: str) -> str:
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=settings.signed_link_exp_minutes)
        payload = {
            "shop_id": shop_id,
            "typ": "line_login_link",
            "iss": settings.jwt_issuer,
            "exp": int(expires_at.timestamp()),
        }
        return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")

    def _build_welcome_flex(self, liff_url: str, image_url: Optional[str]) -> FlexMessage:
        hero = None
        if image_url:
            hero = FlexImage(
                url=image_url,
                size="full",
                aspect_mode="cover",
                aspect_ratio="20:13",
            )

        body = FlexBox(
            layout="vertical",
            spacing="sm",
            contents=[
                FlexText(
                    text="ยินดีต้อนรับสู่ MIA ค่ะ",
                    weight="bold",
                    size="lg",
                    color="#3B7F78",
                ),
                FlexText(
                    text="กดปุ่มด้านล่างเพื่อเริ่มตั้งค่าร้านและใช้งานผู้ช่วย AI",
                    size="sm",
                    wrap=True,
                ),
            ],
        )

        footer = FlexBox(
            layout="vertical",
            spacing="sm",
            contents=[
                FlexButton(
                    style="primary",
                    color="#D97745",
                    action=URIAction(label="เริ่มต้นใช้งาน", uri=liff_url),
                )
            ],
        )

        bubble = FlexBubble(body=body, footer=footer, hero=hero)
        return FlexMessage(alt_text="เริ่มต้นใช้งาน MIA", contents=bubble)

    async def send_welcome_message(
        self,
        shop: Shop,
        reply_token: Optional[str]
    ) -> None:
        if not reply_token:
            return

        channel_access_token = shop.line_config.get("channelAccessToken") if shop.line_config else None
        if not channel_access_token:
            return

        if not settings.web_login_url:
            logger.warning("WEB_LOGIN_URL not configured, skipping welcome message")
            return

        signed_token = self._create_signed_login_token(shop.shop_id)
        web_login_url = self._build_web_login_url(settings.web_login_url, signed_token)
        welcome = self._build_welcome_flex(web_login_url, settings.liff_welcome_image_url)
        await self._send_reply_messages(channel_access_token, reply_token, [welcome])
    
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

            config = shop.line_config
            if destination in (
                config.get("botBasicId"),
                config.get("lineUserId"),
                config.get("lineAccountId"),
            ):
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
                with ApiClient(configuration) as api_client:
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
            await self._send_reply_messages(
                channel_access_token,
                reply_token,
                [TextMessage(text=message)]
            )
            logger.info("Sent reply message to LINE")
        except Exception as e:
            logger.error(f"Failed to send LINE reply: {str(e)}")
            raise

    def _zone1_step_for_key(self, key: str) -> Optional[int]:
        for index, (field_key, _) in enumerate(self.ZONE1_FIELDS, start=1):
            if field_key == key:
                return index
        return None

    def _onboarding_enabled(self, shop: Shop) -> bool:
        if shop.ai_settings is None:
            return True
        return bool(shop.ai_settings.get("onboarding_enabled", True))

    def _onboarding_ai_enabled(self, shop: Shop) -> bool:
        if shop.ai_settings is None:
            return True
        return bool(shop.ai_settings.get("onboarding_ai", True))

    def _validate_zone1_field(
        self,
        key: str,
        value: Any,
        collected: Dict[str, Any]
    ) -> Tuple[bool, Optional[str]]:
        if value is None:
            return False, "ข้อมูลไม่ครบ"

        if key == "full_name":
            parts = [p for p in str(value).strip().split(" ") if p]
            if len(parts) < 2:
                return False, "ขอชื่อและนามสกุลให้ครบหน่อยค่ะ"
            return True, None

        if key == "contact_phone":
            digits = self._normalize_digits(str(value))
            if len(digits) != 10:
                return False, "รูปแบบเบอร์มือถือไม่ถูกต้อง กรุณาใส่ 10 หลักค่ะ"
            return True, None

        if key == "promptpay_id":
            digits = self._normalize_digits(str(value))
            if len(digits) not in (10, 13):
                return False, "กรุณาใส่เบอร์โทร 10 หลัก หรือเลขบัตรประชาชน 13 หลักค่ะ"
            return True, None

        if key == "shop_name":
            if not str(value).strip():
                return False, "กรุณาใส่ชื่อร้านค้าด้วยค่ะ"
            return True, None

        if key == "first_product":
            if not isinstance(value, dict):
                return False, "กรุณาพิมพ์ชื่อสินค้าและราคา เช่น “เสื้อยืด 290”"
            name = str(value.get("name", "")).strip()
            price = value.get("price")
            if not name or price is None:
                return False, "กรุณาพิมพ์ชื่อสินค้าและราคา เช่น “เสื้อยืด 290”"
            return True, None

        return True, None

    async def _apply_ai_extraction(
        self,
        shop: Shop,
        collected: Dict[str, Any],
        message_text: str,
        editing_field: Optional[str]
    ) -> Dict[str, Any]:
        if not self._onboarding_ai_enabled(shop):
            return collected

        extracted = await self.ai_handler.extract_onboarding_fields(
            collected,
            message_text
        )
        if not extracted:
            return collected

        updated = dict(collected)
        allowed_fields = {field[0] for field in self.ZONE1_FIELDS}

        def assign_field(key: str, value: Any):
            if editing_field and key != editing_field:
                return
            if key in allowed_fields and value is not None:
                if key in ("contact_phone", "promptpay_id"):
                    updated[key] = self._normalize_digits(str(value))
                else:
                    updated[key] = value

        assign_field("full_name", extracted.get("full_name"))
        assign_field("contact_phone", extracted.get("contact_phone"))
        assign_field("promptpay_id", extracted.get("promptpay_id"))
        assign_field("shop_name", extracted.get("shop_name"))

        product_name = extracted.get("product_name")
        product_price = extracted.get("product_price")
        product_description = extracted.get("product_description")

        if (product_name or product_price) and (not editing_field or editing_field == "first_product"):
            product = dict(updated.get("first_product") or {})
            if product_name:
                product["name"] = product_name
            if product_price is not None:
                try:
                    product["price"] = float(product_price)
                except (TypeError, ValueError):
                    pass
            if product_description:
                product["description"] = product_description
            if product:
                updated["first_product"] = product

        return updated

    async def start_intake_if_needed(
        self,
        session: AsyncSession,
        shop: Shop,
        line_user_id: str,
        reply_token: Optional[str]
    ) -> None:
        if not reply_token or not self._onboarding_enabled(shop):
            return

        onboarding = await self._get_onboarding_session(session, shop.shop_id, line_user_id)
        if onboarding and onboarding.status == "completed":
            return

        if onboarding is None:
            onboarding = await self._create_onboarding_session(session, shop.shop_id, line_user_id)

        channel_access_token = shop.line_config.get("channelAccessToken") if shop.line_config else None
        if not channel_access_token:
            return

        if onboarding.status == "awaiting_confirm":
            summary = self._build_zone1_summary_flex(onboarding.collected_data or {})
            await self._send_reply_messages(channel_access_token, reply_token, [summary])
            return

        if onboarding.zone == 2:
            question = await self._get_onboarding_question(
                shop,
                2,
                onboarding.current_step,
                onboarding.collected_data or {},
                None
            )
        else:
            question = await self._get_onboarding_question(
                shop,
                1,
                onboarding.current_step,
                onboarding.collected_data or {},
                None
            )

        await self._send_reply_messages(
            channel_access_token,
            reply_token,
            [TextMessage(text=question)]
        )

    async def process_postback_event(
        self,
        session: AsyncSession,
        shop: Shop,
        event_data: Dict[str, Any]
    ) -> None:
        postback = event_data.get("postback", {})
        data = postback.get("data")
        if not data or not data.startswith("intake:"):
            return

        reply_token = event_data.get("replyToken")
        if not reply_token:
            return

        line_user_id = event_data.get("source", {}).get("userId")
        if not line_user_id:
            return

        onboarding = await self._get_onboarding_session(session, shop.shop_id, line_user_id)
        if not onboarding:
            return

        channel_access_token = shop.line_config.get("channelAccessToken") if shop.line_config else None
        if not channel_access_token:
            return

        if data == "intake:confirm":
            await self._persist_zone1_data(session, shop, onboarding.collected_data or {})
            onboarding.status = "zone2_collecting"
            onboarding.zone = 2
            onboarding.current_step = 1
            await self._save_onboarding_session(session, onboarding)

            zone2_question = await self._get_onboarding_question(
                shop,
                2,
                onboarding.current_step,
                onboarding.collected_data or {},
                None
            )
            await self._send_reply_messages(
                channel_access_token,
                reply_token,
                [
                    TextMessage(text="บันทึกข้อมูลเรียบร้อยค่ะ ต่อด้วยคำถามเพิ่มเติม (ถ้าไม่สะดวกพิมพ์ “ข้าม”)"),
                    TextMessage(text=zone2_question),
                ],
            )
            return

        if data == "intake:edit":
            edit_flex = self._build_zone1_edit_flex()
            await self._send_reply_messages(channel_access_token, reply_token, [edit_flex])
            return

        if data.startswith("intake:edit:"):
            field_key = data.split("intake:edit:", 1)[1].strip()
            step = self._zone1_step_for_key(field_key)
            if not step:
                return

            collected = dict(onboarding.collected_data or {})
            collected["_editing_field"] = field_key
            collected.pop(field_key, None)
            onboarding.collected_data = collected
            onboarding.zone = 1
            onboarding.status = "zone1_collecting"
            onboarding.current_step = step
            await self._save_onboarding_session(session, onboarding)

            question = await self._get_onboarding_question(
                shop,
                1,
                step,
                onboarding.collected_data or {},
                None,
                field_key=field_key
            )
            await self._send_reply_messages(
                channel_access_token,
                reply_token,
                [TextMessage(text=question)]
            )

    async def handle_intake_message(
        self,
        session: AsyncSession,
        shop: Shop,
        line_user_id: str,
        reply_token: str,
        message_text: str,
        message_type: str = "text",
        event_data: Optional[Dict[str, Any]] = None
    ) -> bool:
        if not self._onboarding_enabled(shop):
            return False

        onboarding = await self._get_onboarding_session(session, shop.shop_id, line_user_id)
        if onboarding and onboarding.status == "completed":
            return False

        channel_access_token = shop.line_config.get("channelAccessToken") if shop.line_config else None
        if not channel_access_token:
            return False

        if onboarding is None:
            onboarding = await self._create_onboarding_session(session, shop.shop_id, line_user_id)
            question = await self._get_onboarding_question(
                shop,
                1,
                1,
                {},
                message_text
            )
            await self._send_reply_messages(
                channel_access_token,
                reply_token,
                [TextMessage(text=question)]
            )
            return True

        if onboarding.status == "awaiting_confirm":
            summary = self._build_zone1_summary_flex(onboarding.collected_data or {})
            await self._send_reply_messages(channel_access_token, reply_token, [summary])
            return True

        if onboarding.zone == 1:
            if message_type != "text":
                current_key = self.ZONE1_FIELDS[onboarding.current_step - 1][0]
                if current_key != "first_product_images":
                    question = await self._get_onboarding_question(
                        shop,
                        1,
                        onboarding.current_step,
                        onboarding.collected_data or {},
                        None
                    )
                    await self._send_reply_messages(
                        channel_access_token,
                        reply_token,
                        [TextMessage(text=question)]
                    )
                    return True
            await self._handle_zone1_message(
                session,
                onboarding,
                shop,
                channel_access_token,
                reply_token,
                message_text,
                message_type=message_type,
                event_data=event_data,
                line_user_id=line_user_id
            )
            return True

        if onboarding.zone == 2:
            await self._handle_zone2_message(
                session,
                shop,
                onboarding,
                channel_access_token,
                reply_token,
                message_text,
                message_type=message_type,
                event_data=event_data,
                line_user_id=line_user_id
            )
            return True

        return False

    async def _handle_zone1_message(
        self,
        session: AsyncSession,
        onboarding: OnboardingSession,
        shop: Shop,
        channel_access_token: str,
        reply_token: str,
        message_text: str,
        message_type: str = "text",
        event_data: Optional[Dict[str, Any]] = None,
        line_user_id: Optional[str] = None
    ) -> None:
        collected = dict(onboarding.collected_data or {})
        editing_field = collected.pop("_editing_field", None)

        step = onboarding.current_step
        if editing_field:
            editing_step = self._zone1_step_for_key(editing_field)
            if editing_step:
                step = editing_step

        # AI extraction (hybrid): allow free-form answers
        if message_type == "text":
            collected = await self._apply_ai_extraction(
                shop,
                collected,
                message_text,
                editing_field
            )

        # Handle optional product image step explicitly
        if not editing_field and self.ZONE1_FIELDS[step - 1][0] == "first_product_images":
            product = dict(collected.get("first_product") or {})
            image_urls = product.get("image_urls")
            if not isinstance(image_urls, list):
                image_urls = []

            if message_type == "image":
                message = (event_data or {}).get("message", {})
                message_id = message.get("id")
                if message_id:
                    image_bytes = self._download_line_message_content(
                        channel_access_token,
                        message_id
                    )
                    if image_bytes:
                        shop_slug = self._slugify(collected.get("shop_name") or shop.name)
                        date_path = datetime.utcnow().strftime("%Y/%m/%d")
                        object_name = (
                            f"uploads/{shop_slug}/{date_path}/{uuid.uuid4().hex}.jpg"
                        )
                        public_url = self._upload_image_to_gcs(
                            image_bytes,
                            object_name
                        )
                        if public_url:
                            image_urls.append(public_url)
                            product["image_urls"] = image_urls
                            collected["first_product"] = product
                            onboarding.collected_data = collected
                            await self._save_onboarding_session(session, onboarding)
                            if len(image_urls) < 2:
                                await self._send_reply_messages(
                                    channel_access_token,
                                    reply_token,
                                    [
                                        TextMessage(
                                            text="รับรูปแล้วค่ะ ถ้ามีรูปเพิ่มส่งได้อีก หรือพิมพ์ “ข้าม” เพื่อไปต่อ"
                                        )
                                    ]
                                )
                                return
                            # proceed to summary after max images
                        else:
                            await self._send_reply_messages(
                                channel_access_token,
                                reply_token,
                                [TextMessage(text="ขออภัยค่ะ รับรูปไม่สำเร็จ ลองส่งใหม่อีกครั้งนะคะ")]
                            )
                            return
                # fall through if message_id missing

            if message_type == "text" and message_text.strip() in {"ข้าม", "skip", "ไม่สะดวก", "ถัดไป"}:
                onboarding.collected_data = collected
                onboarding.status = "awaiting_confirm"
                await self._save_onboarding_session(session, onboarding)
                summary = self._build_zone1_summary_flex(collected)
                await self._send_reply_messages(channel_access_token, reply_token, [summary])
                return

            if message_type != "image":
                await self._send_reply_messages(
                    channel_access_token,
                    reply_token,
                    [TextMessage(text="ถ้าต้องการส่งรูป กรุณาส่งรูปภาพ หรือพิมพ์ “ข้าม” เพื่อไปต่อค่ะ")]
                )
                return

        if editing_field:
            value = collected.get(editing_field)
            if value is None:
                is_valid, parsed_value, error = self._validate_zone1_answer(step, message_text, collected)
                if not is_valid and editing_field == "first_product":
                    parsed_product = self._parse_product(message_text)
                    if parsed_product:
                        parsed_value = parsed_product
                        is_valid = True
                if not is_valid:
                    question = await self._get_onboarding_question(
                        shop,
                        1,
                        step,
                        collected,
                        message_text,
                        field_key=editing_field
                    )
                    await self._send_reply_messages(
                        channel_access_token,
                        reply_token,
                        [
                            TextMessage(text=error or "ข้อมูลไม่ถูกต้องค่ะ"),
                            TextMessage(text=question)
                        ]
                    )
                    return
                value = parsed_value

            collected[editing_field] = value
            is_valid, error = self._validate_zone1_field(editing_field, value, collected)
            if not is_valid:
                question = await self._get_onboarding_question(
                    shop,
                    1,
                    step,
                    collected,
                    message_text,
                    field_key=editing_field
                )
                await self._send_reply_messages(
                    channel_access_token,
                    reply_token,
                    [
                        TextMessage(text=error or "ข้อมูลไม่ถูกต้องค่ะ"),
                        TextMessage(text=question)
                    ]
                )
                return

            onboarding.collected_data = collected
            onboarding.status = "awaiting_confirm"
            await self._save_onboarding_session(session, onboarding)
            summary = self._build_zone1_summary_flex(collected)
            await self._send_reply_messages(channel_access_token, reply_token, [summary])
            return

        # Validate any AI-extracted values and remove invalid ones
        for field_key, _ in self.ZONE1_FIELDS:
            if field_key in collected:
                ok, _error = self._validate_zone1_field(field_key, collected.get(field_key), collected)
                if not ok:
                    collected.pop(field_key, None)

        # Determine missing fields after AI extraction
        missing_fields = []
        for field_key, _ in self.ZONE1_FIELDS:
            if field_key not in collected:
                missing_fields.append(field_key)

        if not missing_fields:
            onboarding.status = "awaiting_confirm"
            onboarding.collected_data = collected
            await self._save_onboarding_session(session, onboarding)
            summary = self._build_zone1_summary_flex(collected)
            await self._send_reply_messages(channel_access_token, reply_token, [summary])
            return

        # Focus on the next missing field in order
        missing_key = missing_fields[0]
        step = self._zone1_step_for_key(missing_key) or step
        onboarding.current_step = step

        is_valid, value, error = self._validate_zone1_answer(step, message_text, collected)
        if not is_valid:
            # Try parsing product for step 5 as fallback
            if step == 5:
                parsed_product = self._parse_product(message_text)
                if parsed_product:
                    collected["first_product"] = parsed_product
                    onboarding.collected_data = collected
                    onboarding.status = "awaiting_confirm"
                    await self._save_onboarding_session(session, onboarding)
                    summary = self._build_zone1_summary_flex(collected)
                    await self._send_reply_messages(channel_access_token, reply_token, [summary])
                    return

            onboarding.collected_data = collected
            await self._save_onboarding_session(session, onboarding)

            question = await self._get_onboarding_question(
                shop,
                1,
                step,
                collected,
                message_text,
                field_key=self.ZONE1_FIELDS[step - 1][0]
            )
            await self._send_reply_messages(
                channel_access_token,
                reply_token,
                [
                    TextMessage(text=error or "ข้อมูลไม่ถูกต้องค่ะ"),
                    TextMessage(text=question)
                ]
            )
            return

        field_key = self.ZONE1_FIELDS[step - 1][0]
        collected[field_key] = value
        onboarding.collected_data = collected

        if editing_field:
            onboarding.status = "awaiting_confirm"
            await self._save_onboarding_session(session, onboarding)
            summary = self._build_zone1_summary_flex(collected)
            await self._send_reply_messages(channel_access_token, reply_token, [summary])
            return

        # Determine next missing field after capturing current answer
        missing_fields = []
        for field_key, _ in self.ZONE1_FIELDS:
            if field_key not in collected:
                missing_fields.append(field_key)

        if not missing_fields:
            onboarding.status = "awaiting_confirm"
            onboarding.current_step = step
            await self._save_onboarding_session(session, onboarding)
            summary = self._build_zone1_summary_flex(collected)
            await self._send_reply_messages(channel_access_token, reply_token, [summary])
            return

        next_key = missing_fields[0]
        next_step = self._zone1_step_for_key(next_key) or step + 1
        onboarding.current_step = next_step
        await self._save_onboarding_session(session, onboarding)
        question = await self._get_onboarding_question(
            shop,
            1,
            next_step,
            collected,
            message_text,
            field_key=next_key
        )
        await self._send_reply_messages(
            channel_access_token,
            reply_token,
            [TextMessage(text=question)]
        )

    async def _handle_zone2_message(
        self,
        session: AsyncSession,
        shop: Shop,
        onboarding: OnboardingSession,
        channel_access_token: str,
        reply_token: str,
        message_text: str,
        message_type: str = "text",
        event_data: Optional[Dict[str, Any]] = None,
        line_user_id: Optional[str] = None
    ) -> None:
        if message_type == "text" and message_text.strip() in {"ข้าม", "skip", "ไม่สะดวก", "ถัดไป"}:
            onboarding.status = "completed"
            await self._save_onboarding_session(session, onboarding)
            await self._persist_zone2_data(session, shop, onboarding.collected_data or {})
            await self._send_reply_messages(
                channel_access_token,
                reply_token,
                [TextMessage(text="รับทราบค่ะ หากต้องการอัปเดตข้อมูลเพิ่มเติม พิมพ์ได้ตลอดเลยนะคะ")]
            )
            return

        step = onboarding.current_step
        field_key = self.ZONE2_FIELDS[step - 1][0]
        collected = dict(onboarding.collected_data or {})
        zone2_data = dict(collected.get("zone2") or {})

        if field_key == "has_storefront":
            if message_type == "location":
                message = (event_data or {}).get("message", {})
                zone2_data["storefront_location"] = {
                    "latitude": message.get("latitude"),
                    "longitude": message.get("longitude"),
                    "address": message.get("address"),
                    "title": message.get("title"),
                }
                zone2_data["has_storefront"] = True
            elif message_type == "text":
                text_value = message_text.strip()
                zone2_data["storefront_text"] = text_value
                if text_value in {"ไม่มี", "ไม่มีครับ", "ไม่มีค่ะ", "no"}:
                    zone2_data["has_storefront"] = False
                else:
                    zone2_data["has_storefront"] = True
            else:
                # Unsupported type, ask again
                question = await self._get_onboarding_question(
                    shop,
                    2,
                    step,
                    collected,
                    message_text,
                    field_key=field_key
                )
                await self._send_reply_messages(
                    channel_access_token,
                    reply_token,
                    [TextMessage(text=question)]
                )
                return

            collected["zone2"] = zone2_data
            onboarding.collected_data = collected

        elif field_key == "images":
            if message_type == "image":
                message = (event_data or {}).get("message", {})
                message_id = message.get("id")
                if message_id:
                    image_bytes = self._download_line_message_content(
                        channel_access_token,
                        message_id
                    )
                    if image_bytes:
                        object_name = (
                            f"onboarding/{shop.shop_id}/"
                            f"{line_user_id or 'unknown'}/"
                            f"{uuid.uuid4().hex}.jpg"
                        )
                        public_url = self._upload_image_to_gcs(image_bytes, object_name)
                        if public_url:
                            images = zone2_data.get("images") or []
                            if not isinstance(images, list):
                                images = []
                            images.append(public_url)
                            zone2_data["images"] = images
                            collected["zone2"] = zone2_data
                            onboarding.collected_data = collected
                            await self._save_onboarding_session(session, onboarding)
                            await self._send_reply_messages(
                                channel_access_token,
                                reply_token,
                                [
                                    TextMessage(
                                        text="รับรูปแล้วค่ะ ถ้ามีรูปเพิ่มส่งมาได้เลย หรือพิมพ์ “ข้าม” เพื่อไปต่อ"
                                    )
                                ]
                            )
                            return

                await self._send_reply_messages(
                    channel_access_token,
                    reply_token,
                    [TextMessage(text="ขออภัยค่ะ รับรูปไม่สำเร็จ ลองส่งใหม่อีกครั้งนะคะ")]
                )
                return

            if message_type == "text":
                if message_text.strip() in {"ข้าม", "skip", "ไม่สะดวก", "ถัดไป"}:
                    onboarding.collected_data = collected
                else:
                    await self._send_reply_messages(
                        channel_access_token,
                        reply_token,
                        [TextMessage(text="ถ้าต้องการส่งรูป ให้ส่งรูปมาได้เลยค่ะ หรือพิมพ์ “ข้าม” เพื่อไปต่อ")]
                    )
                    return
            else:
                await self._send_reply_messages(
                    channel_access_token,
                    reply_token,
                    [TextMessage(text="กรุณาส่งเป็นรูปภาพ หรือพิมพ์ “ข้าม” เพื่อไปต่อค่ะ")]
                )
                return

        else:
            if message_type != "text":
                question = await self._get_onboarding_question(
                    shop,
                    2,
                    step,
                    collected,
                    message_text,
                    field_key=field_key
                )
                await self._send_reply_messages(
                    channel_access_token,
                    reply_token,
                    [TextMessage(text=question)]
                )
                return

            zone2_data[field_key] = message_text.strip()
            collected["zone2"] = zone2_data
            onboarding.collected_data = collected

        next_step = step + 1
        if next_step > len(self.ZONE2_FIELDS):
            onboarding.status = "completed"
            onboarding.current_step = step
            await self._save_onboarding_session(session, onboarding)
            await self._persist_zone2_data(session, shop, collected)
            await self._send_reply_messages(
                channel_access_token,
                reply_token,
                [TextMessage(text="ขอบคุณค่ะ ข้อมูลครบแล้ว ถ้าต้องการอัปเดตเพิ่มเติมสามารถพิมพ์มาได้เลยค่ะ")]
            )
            return

        onboarding.current_step = next_step
        await self._save_onboarding_session(session, onboarding)
        question = await self._get_onboarding_question(
            shop,
            2,
            next_step,
            collected,
            message_text
        )
        await self._send_reply_messages(
            channel_access_token,
            reply_token,
            [TextMessage(text=question)]
        )

    async def _persist_zone1_data(
        self,
        session: AsyncSession,
        shop: Shop,
        collected: Dict[str, Any]
    ) -> None:
        profile = dict(shop.business_profile or {})
        promptpay_id = collected.get("promptpay_id")
        promptpay_type = "phone" if promptpay_id and len(promptpay_id) == 10 else "national_id"

        profile.update({
            "owner_full_name": collected.get("full_name"),
            "contact_phone": collected.get("contact_phone"),
            "promptpay_id": promptpay_id,
            "promptpay_type": promptpay_type if promptpay_id else None,
            "zone1_completed": True,
            "zone1_completed_at": datetime.utcnow().isoformat() + "Z",
        })

        shop.business_profile = profile
        shop.name = collected.get("shop_name") or shop.name
        shop.updated_at = datetime.utcnow()
        session.add(shop)

        product = collected.get("first_product")
        if product:
            new_product = Product(
                shop_id=shop.shop_id,
                name=product.get("name", "สินค้า"),
                price=float(product.get("price", 0)),
                stock=0,
                is_active=True,
                attributes={},
                description_text=None,
            )
            image_urls = product.get("image_urls")
            if image_urls:
                if isinstance(image_urls, list):
                    new_product.attributes = {
                        **(new_product.attributes or {}),
                        "imageUrls": image_urls,
                        "imageUrl": image_urls[0],
                    }
            session.add(new_product)

        await session.commit()

    async def _persist_zone2_data(
        self,
        session: AsyncSession,
        shop: Shop,
        collected: Dict[str, Any]
    ) -> None:
        zone2_data = dict(collected.get("zone2") or {})
        if not zone2_data:
            return

        profile = dict(shop.business_profile or {})
        profile["zone2"] = zone2_data
        profile["zone2_completed_at"] = datetime.utcnow().isoformat() + "Z"
        shop.business_profile = profile
        shop.updated_at = datetime.utcnow()
        session.add(shop)
        await session.commit()
    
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
            message = event_data.get("message", {})
            message_type = message.get("type")
            reply_token = event_data.get("replyToken")

            if message_type != "text":
                intake_handled = await self.handle_intake_message(
                    session,
                    shop,
                    line_user_id,
                    reply_token,
                    message_text="",
                    message_type=message_type,
                    event_data=event_data
                )
                if intake_handled:
                    return

                logger.info(f"Ignoring non-text message: {message_type}")
                return

            message_text = message.get("text", "")
            
            # Get LINE credentials
            channel_access_token = shop.line_config.get("channelAccessToken")
            
            log_with_context(
                logger,
                "info",
                "Processing message event",
                shop_id=shop.shop_id,
                line_user_id=line_user_id,
                message_preview=message_text[:50]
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

            # Step 3.5: Onboarding intake flow (Zone1/Zone2)
            intake_handled = await self.handle_intake_message(
                session,
                shop,
                line_user_id,
                reply_token,
                message_text=message_text,
                message_type="text",
                event_data=event_data
            )
            if intake_handled:
                return
            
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
