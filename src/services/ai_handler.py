"""
AI handler for RAG-powered chat responses using Vertex AI Gemini.
Constructs prompts with context and generates natural Thai responses.
"""
from typing import List, Dict, Any, Optional
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
import vertexai
from vertexai.generative_models import GenerativeModel, ChatSession

from src.models import ChatEvent, Shop
from src.config import settings
from src.services.vector_db import get_vector_service
from src.utils.logger import setup_logger, log_with_context

logger = setup_logger(__name__, settings.log_level)

# Initialize Vertex AI
vertexai.init(
    project=settings.google_cloud_project,
    location=settings.vertex_ai_location
)


class AIHandler:
    """AI handler for generating context-aware chat responses."""
    
    def __init__(self):
        """Initialize Gemini model."""
        self.model = GenerativeModel(settings.vertex_ai_chat_model)
        self.vector_service = get_vector_service()
        logger.info(f"AI handler initialized with model: {settings.vertex_ai_chat_model}")
    
    async def get_chat_history(
        self,
        session: AsyncSession,
        shop_id: str,
        customer_id: str,
        limit: int = 5
    ) -> List[Dict[str, str]]:
        """
        Retrieve recent chat history for context.
        
        Args:
            session: Database session
            shop_id: Shop identifier
            customer_id: Customer identifier
            limit: Number of recent messages to retrieve
        
        Returns:
            List of chat messages with role and content
        """
        query = (
            select(ChatEvent)
            .where(ChatEvent.shop_id == shop_id)
            .where(ChatEvent.customer_id == customer_id)
            .order_by(ChatEvent.timestamp.desc())
            .limit(limit)
        )
        
        result = await session.execute(query)
        events = result.scalars().all()
        
        # Reverse to get chronological order
        history = [
            {"role": event.role, "content": event.content}
            for event in reversed(events)
        ]
        
        return history
    
    def construct_prompt(
        self,
        shop_name: str,
        user_message: str,
        rag_context: Dict[str, Any],
        chat_history: List[Dict[str, str]]
    ) -> str:
        """
        Construct system prompt with RAG context and chat history.
        
        Args:
            shop_name: Name of the shop
            user_message: Current user message
            rag_context: RAG context with products and knowledge
            chat_history: Recent chat history
        
        Returns:
            Formatted prompt for Gemini
        """
        # Format products
        products_text = ""
        if rag_context.get("products"):
            products_text = "**สินค้าที่เกี่ยวข้อง:**\n"
            for p in rag_context["products"]:
                products_text += f"- {p['name']}: ฿{p['price']:,.2f} (สต็อก: {p['stock']})\n"
                if p.get("description"):
                    products_text += f"  {p['description']}\n"
        
        # Format knowledge
        knowledge_text = ""
        if rag_context.get("knowledge"):
            knowledge_text = "**ข้อมูลที่เกี่ยวข้อง:**\n"
            for k in rag_context["knowledge"]:
                knowledge_text += f"- [{k['type']}] {k['content']}\n"
        
        # Format chat history
        history_text = ""
        if chat_history:
            history_text = "**ประวัติการสนทนา:**\n"
            for msg in chat_history[-3:]:  # Last 3 messages
                role_thai = "ลูกค้า" if msg["role"] == "user" else "ผู้ช่วย"
                history_text += f"{role_thai}: {msg['content']}\n"
        
        # Construct full prompt
        prompt = f"""คุณคือผู้ช่วยอัจฉริยะของร้าน "{shop_name}" 

ข้อมูลบริบท:
{products_text}
{knowledge_text}

{history_text}

คำถามจากลูกค้า: {user_message}

คำแนะนำ:
- ตอบเป็นภาษาไทยที่เป็นธรรมชาติและเป็นมิตร
- ใช้ข้อมูลจากบริบทที่ให้มาในการตอบ
- ถ้าลูกค้าสนใจซื้อสินค้า ให้แนะนำและอธิบายรายละเอียด
- ถ้าไม่มีข้อมูลที่เกี่ยวข้อง ให้บอกว่าจะสอบถามเจ้าของร้านให้
- ตอบสั้นกระชับ ไม่เกิน 3-4 ประโยค

กรุณาตอบ:"""
        
        return prompt
    
    async def generate_reply(
        self,
        session: AsyncSession,
        shop: Shop,
        customer_id: str,
        user_message: str
    ) -> str:
        """
        Generate AI reply using RAG and Gemini.
        
        Args:
            session: Database session
            shop: Shop object
            customer_id: Customer identifier
            user_message: User's message
        
        Returns:
            AI-generated reply
        """
        try:
            # Get RAG context
            rag_context = await self.vector_service.get_rag_context(
                session,
                shop.shop_id,
                user_message
            )
            
            # Get chat history
            chat_history = await self.get_chat_history(
                session,
                shop.shop_id,
                customer_id,
                limit=5
            )
            
            # Construct prompt
            prompt = self.construct_prompt(
                shop.name,
                user_message,
                rag_context,
                chat_history
            )
            
            log_with_context(
                logger,
                "info",
                "Generating AI reply",
                shop_id=shop.shop_id,
                customer_id=customer_id,
                products_found=len(rag_context.get("products", [])),
                knowledge_found=len(rag_context.get("knowledge", []))
            )
            
            # Generate response
            response = self.model.generate_content(prompt)
            reply_text = response.text.strip()
            
            log_with_context(
                logger,
                "info",
                "AI reply generated successfully",
                shop_id=shop.shop_id,
                customer_id=customer_id,
                reply_length=len(reply_text)
            )
            
            return reply_text
            
        except Exception as e:
            log_with_context(
                logger,
                "error",
                f"Failed to generate AI reply: {str(e)}",
                shop_id=shop.shop_id,
                customer_id=customer_id,
                error=str(e)
            )
            # Fallback response
            return "ขออภัยค่ะ ขณะนี้ระบบมีปัญหาชั่วคราว กรุณาลองใหม่อีกครั้งหรือติดต่อเจ้าของร้านโดยตรงค่ะ"


# Global AI handler instance
_ai_handler: Optional[AIHandler] = None


def get_ai_handler() -> AIHandler:
    """Get or create the global AI handler instance."""
    global _ai_handler
    if _ai_handler is None:
        _ai_handler = AIHandler()
    return _ai_handler
