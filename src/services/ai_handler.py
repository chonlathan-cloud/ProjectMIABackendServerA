"""
AI handler for RAG-powered chat responses using Vertex AI Gemini.
Constructs prompts with context and generates natural Thai responses.
"""
from typing import List, Dict, Any, Optional
import json
import re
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
- ใช้น้ำเสียงสุภาพมาก กระชับเหมือนผู้ช่วยร้าน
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

    async def generate_shop_reply(
        self,
        session: AsyncSession,
        shop: Shop,
        user_message: str
    ) -> str:
        """
        Generate AI reply using RAG context without customer-specific history.
        """
        try:
            rag_context = await self.vector_service.get_rag_context(
                session,
                shop.shop_id,
                user_message
            )
            prompt = self.construct_prompt(
                shop.name,
                user_message,
                rag_context,
                chat_history=[]
            )
            response = self.model.generate_content(prompt)
            reply_text = response.text.strip()
            return reply_text
        except Exception as e:
            log_with_context(
                logger,
                "error",
                f"Failed to generate shop reply: {str(e)}",
                shop_id=shop.shop_id,
                error=str(e)
            )
            return "ขออภัยค่ะ ระบบไม่สามารถตอบได้ในขณะนี้ค่ะ"

    async def extract_ai_action(self, user_message: str) -> Dict[str, Any]:
        """
        Extract action intent for AI Chat UI.
        Supported intents: create_product, remove_product, sales_today, unknown
        """
        prompt = f"""
คุณคือผู้ช่วยวิเคราะห์ intent สำหรับคำสั่งร้านค้า
ให้ตอบเป็น JSON เท่านั้น

ข้อความผู้ใช้:
{user_message}

รูปแบบผลลัพธ์:
{{
  "intent": "create_product" | "remove_product" | "sales_today" | "unknown",
  "product_name": string | null,
  "product_price": number | null
}}

กติกา:
- ถ้าเป็นการเพิ่มสินค้า/บริการ ให้ intent = create_product
- ถ้าเป็นการลด/ลบสินค้า ให้ intent = remove_product
- ถ้าเป็นการถามยอดขายวันนี้ ให้ intent = sales_today
- ถ้าไม่แน่ใจให้ unknown
- ดึงราคาเป็นตัวเลข ถ้าไม่มีให้ null
"""
        try:
            response = self.model.generate_content(prompt)
            raw_text = (response.text or "").strip()
            data = self._extract_json_object(raw_text) or {}
            return data if isinstance(data, dict) else {}
        except Exception as e:
            log_with_context(
                logger,
                "error",
                f"Failed to extract AI action: {str(e)}",
                error=str(e)
            )
            return {}

    def _extract_json_object(self, text: str) -> Optional[Dict[str, Any]]:
        if not text:
            return None
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            return None
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            return None

    async def extract_onboarding_fields(
        self,
        collected: Dict[str, Any],
        user_message: str
    ) -> Dict[str, Any]:
        """
        Extract onboarding fields from a free-form user message.
        Returns a dict with possible keys:
        full_name, contact_phone, promptpay_id, shop_name, product_name, product_price, product_description
        """
        try:
            prompt = f"""
คุณคือผู้ช่วยสำหรับสกัดข้อมูล onboarding จากข้อความของผู้ใช้
ให้ดึงข้อมูลเฉพาะที่ผู้ใช้ระบุอย่างชัดเจนเท่านั้น (ห้ามเดา)
ถ้าไม่มี ให้ใช้ null

ข้อมูลที่มีอยู่แล้ว (ถ้ามี):
{json.dumps(collected or {}, ensure_ascii=False)}

ข้อความผู้ใช้:
{user_message}

ให้ตอบเป็น JSON เท่านั้น รูปแบบนี้:
{{
  "full_name": string|null,
  "contact_phone": string|null,
  "promptpay_id": string|null,
  "shop_name": string|null,
  "product_name": string|null,
  "product_price": number|null,
  "product_description": string|null
}}

กติกา:
- เบอร์โทร/พร้อมเพลย์ ให้ส่งเฉพาะตัวเลข (ไม่ต้องมีขีดหรือเว้นวรรค)
- ถ้าผู้ใช้บอกว่า "ใช้เบอร์เดิม" ให้ใช้ contact_phone ถ้ามี
"""
            response = self.model.generate_content(prompt)
            raw_text = (response.text or "").strip()
            data = self._extract_json_object(raw_text) or {}

            if data.get("promptpay_id") in (None, "null") and "เบอร์เดิม" in user_message:
                contact_phone = collected.get("contact_phone")
                if contact_phone:
                    data["promptpay_id"] = contact_phone

            return data if isinstance(data, dict) else {}
        except Exception as e:
            log_with_context(
                logger,
                "error",
                f"Failed to extract onboarding fields: {str(e)}",
                error=str(e)
            )
            return {}

    async def generate_onboarding_question(
        self,
        zone: int,
        target_field: str,
        collected: Dict[str, Any],
        last_user_message: Optional[str] = None
    ) -> str:
        """
        Generate a single, clear Thai question to collect the target field.
        """
        field_descriptions = {
            "full_name": "ชื่อ-นามสกุลจริง",
            "contact_phone": "เบอร์มือถือสำหรับติดต่อ",
            "promptpay_id": "หมายเลขพร้อมเพลย์ (เบอร์โทรหรือเลขบัตรประชาชน)",
            "shop_name": "ชื่อร้านค้า",
            "first_product": "สินค้าแรก (ชื่อสินค้าและราคา)",
            "first_product_images": "รูปภาพสินค้าแรก",
            "product_details": "รายละเอียดสินค้าเพิ่มเติม",
            "product_updates": "การเพิ่ม/ลด/แก้ไขสินค้า",
            "faq": "คำถาม/คำตอบที่ลูกค้าถามบ่อย",
            "promotion": "โปรโมชั่น",
            "about_business": "ข้อมูลเกี่ยวกับธุรกิจ (ขายอะไร เปิดมานานแค่ไหน)",
            "payment_extra": "ช่องทางรับเงินเพิ่มเติม เช่น QR หรือเลขบัญชี",
            "opening_hours": "เวลาเปิด-ปิดร้าน",
            "has_storefront": "มีหน้าร้านหรือไม่",
            "images": "รูปภาพสินค้า/ร้าน (ถ้ามี)",
        }

        field_label = field_descriptions.get(target_field, target_field)
        extra_instruction = ""
        if target_field == "has_storefront":
            extra_instruction = "ควรถามให้ผู้ใช้แชร์โลเคชันร้าน หรือพิมพ์ที่อยู่สั้นๆ ถ้าไม่มีให้พิมพ์ว่า ไม่มี"
        if target_field == "images":
            extra_instruction = "ควรถามให้ผู้ใช้ส่งรูปภาพ และบอกว่า ถ้าไม่พร้อมให้พิมพ์ ข้าม"
        if target_field == "first_product_images":
            extra_instruction = "ควรถามให้ผู้ใช้ส่งรูปสินค้า และบอกว่า ถ้าไม่พร้อมให้พิมพ์ ข้าม"
        collected_text = json.dumps(collected or {}, ensure_ascii=False)
        last_text = last_user_message or ""

        prompt = f"""
คุณคือผู้ช่วยเก็บข้อมูลสำหรับร้านค้าใน LINE OA
โซน: {zone}
ข้อมูลที่ต้องการ: {field_label}
คำแนะนำเพิ่มเติม: {extra_instruction}

ข้อมูลที่มีแล้ว:
{collected_text}

ข้อความล่าสุดจากผู้ใช้:
{last_text}

สร้างคำถามภาษาไทยที่เป็นธรรมชาติ ชัดเจน และถามเพียง 1 อย่างเท่านั้น
- ถ้าเป็นโซน 2 ให้บอกได้ว่า "ถ้าไม่สะดวกพิมพ์ ข้าม ได้"
- ห้ามถามหลายข้อในประโยคเดียว
- ห้ามอธิบายยาว

ตอบเป็นข้อความคำถามอย่างเดียว ไม่ต้องใส่อื่นๆ:
"""
        try:
            response = self.model.generate_content(prompt)
            question = (response.text or "").strip()
            if not question:
                return ""
            return question
        except Exception as e:
            log_with_context(
                logger,
                "error",
                f"Failed to generate onboarding question: {str(e)}",
                error=str(e)
            )
            return ""


# Global AI handler instance
_ai_handler: Optional[AIHandler] = None


def get_ai_handler() -> AIHandler:
    """Get or create the global AI handler instance."""
    global _ai_handler
    if _ai_handler is None:
        _ai_handler = AIHandler()
    return _ai_handler
