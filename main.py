"""
MIA-Agent (Server A) - LINE Webhook Gateway
FastAPI application for handling LINE webhooks with RAG-powered AI responses.
"""
import json
import os
import uuid
from typing import Dict, Any, Optional, List
from datetime import datetime, timedelta
import jwt
from fastapi import FastAPI, Request, BackgroundTasks, HTTPException, Depends, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from contextlib import asynccontextmanager

from src.config import settings
from src.database import get_session, init_db, get_db_session
from src.services.line_service import get_line_service
from src.services.ai_handler import get_ai_handler
from src.utils.logger import setup_logger, set_correlation_id, log_with_context
from src.models import AIActionDraft, AIActionLog, Product, Order, Shop, ShopMember
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from pydantic import BaseModel

# Initialize logger
logger = setup_logger(__name__, settings.log_level)

# JWT auth for AI chat
security = HTTPBearer()

# Simple in-memory rate limiter: user_id -> list of timestamps
RATE_LIMIT_WINDOW_SECONDS = 60
RATE_LIMIT_MAX_REQUESTS = 10
_rate_limit_store: Dict[str, List[float]] = {}


class AIChatRequest(BaseModel):
    shopId: str
    userId: str
    message: str


class AIConfirmRequest(BaseModel):
    draftId: str
    confirm: bool


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager."""
    # Startup
    logger.info("Starting MIA-Agent (Server A)")
    logger.info(f"Environment: {settings.environment}")
    logger.info(f"Database: {settings.db_url.split('@')[-1]}")  # Log DB host only
    
    # Initialize database (optional - use Alembic in production)
    if settings.environment == "development":
        await init_db()
        logger.info("Database tables initialized")
    
    yield
    
    # Shutdown
    logger.info("Shutting down MIA-Agent (Server A)")


# Create FastAPI app
app = FastAPI(
    title="MIA-Agent (Server A)",
    description="LINE Webhook Gateway with RAG-powered AI responses",
    version="1.0.0",
    lifespan=lifespan
)

# Configure CORS for AI Chat UI
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_correlation_id(request: Request, call_next):
    """Add correlation ID to each request for tracing."""
    correlation_id = str(uuid.uuid4())
    set_correlation_id(correlation_id)
    
    response = await call_next(request)
    response.headers["X-Correlation-ID"] = correlation_id
    
    return response


@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {
        "status": "healthy",
        "service": "mia-agent",
        "environment": settings.environment
    }


def _verify_jwt(credentials: HTTPAuthorizationCredentials = Depends(security)) -> Dict[str, Any]:
    token = credentials.credentials
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=["HS256"],
            issuer=settings.jwt_issuer
        )
        return payload
    except Exception as e:
        raise HTTPException(status_code=401, detail=f"Invalid token: {str(e)}")


def _check_rate_limit(user_id: str) -> None:
    now = datetime.utcnow().timestamp()
    timestamps = _rate_limit_store.get(user_id, [])
    window_start = now - RATE_LIMIT_WINDOW_SECONDS
    timestamps = [ts for ts in timestamps if ts >= window_start]
    if len(timestamps) >= RATE_LIMIT_MAX_REQUESTS:
        raise HTTPException(status_code=429, detail="Too many requests")
    timestamps.append(now)
    _rate_limit_store[user_id] = timestamps


async def _get_sales_today(session: AsyncSession, shop_id: str) -> Dict[str, Any]:
    now = datetime.utcnow()
    start_of_day = datetime(now.year, now.month, now.day)
    end_of_day = start_of_day + timedelta(days=1)

    total_stmt = select(func.coalesce(func.sum(Order.total_amount), 0)).where(
        Order.shop_id == shop_id,
        Order.created_at >= start_of_day,
        Order.created_at < end_of_day
    )
    count_stmt = select(func.count()).select_from(Order).where(
        Order.shop_id == shop_id,
        Order.created_at >= start_of_day,
        Order.created_at < end_of_day
    )

    total_result = await session.execute(total_stmt)
    count_result = await session.execute(count_stmt)
    total_amount = float(total_result.scalar_one() or 0)
    total_orders = int(count_result.scalar_one() or 0)

    return {
        "total_amount": total_amount,
        "total_orders": total_orders
    }


async def _create_action_draft(
    session: AsyncSession,
    shop_id: str,
    user_id: str,
    action_type: str,
    payload: Dict[str, Any]
) -> AIActionDraft:
    draft = AIActionDraft(
        shop_id=shop_id,
        user_id=user_id,
        action_type=action_type,
        payload=payload,
        expires_at=datetime.utcnow() + timedelta(minutes=15)
    )
    session.add(draft)
    await session.commit()
    await session.refresh(draft)

    log = AIActionLog(
        shop_id=shop_id,
        user_id=user_id,
        action_type=action_type,
        status="draft",
        payload=payload
    )
    session.add(log)
    await session.commit()

    return draft


@app.post("/ai/chat")
async def ai_chat(
    payload: AIChatRequest,
    token: Dict[str, Any] = Depends(_verify_jwt),
    session: AsyncSession = Depends(get_session)
):
    if payload.shopId != token.get("shop_id") or payload.userId != token.get("user_id"):
        raise HTTPException(status_code=403, detail="Invalid shop/user context")

    _check_rate_limit(payload.userId)

    shop_stmt = select(Shop).where(Shop.shop_id == payload.shopId)
    shop_result = await session.execute(shop_stmt)
    shop = shop_result.scalar_one_or_none()
    if not shop:
        raise HTTPException(status_code=404, detail="Shop not found")

    ai_handler = get_ai_handler()
    action = await ai_handler.extract_ai_action(payload.message)

    intent = (action.get("intent") or "unknown").strip()
    product_name = action.get("product_name")
    product_price = action.get("product_price")

    # Fallback intent detection
    if intent == "unknown":
        if any(key in payload.message for key in ["ยอดขายวันนี้", "ขายวันนี้"]):
            intent = "sales_today"
        elif "เพิ่ม" in payload.message and ("สินค้า" in payload.message or "บริการ" in payload.message):
            intent = "create_product"
        elif any(key in payload.message for key in ["ลด", "ลบ", "เอาออก"]) and "สินค้า" in payload.message:
            intent = "remove_product"

    if intent == "sales_today":
        sales = await _get_sales_today(session, shop.shop_id)
        if sales["total_orders"] == 0:
            reply = "วันนี้ยังไม่มีรายการขายนะคะ"
        else:
            reply = (
                f"ยอดขายวันนี้ {sales['total_amount']:,.2f} บาท "
                f"จาก {sales['total_orders']} รายการค่ะ"
            )
        return {
            "reply": reply,
            "intent": "sales_today",
            "requiresConfirm": False
        }

    if intent in {"create_product", "remove_product"}:
        if intent == "create_product":
            if not product_name or product_price is None:
                return {
                    "reply": "รบกวนบอกชื่อสินค้าและราคาด้วยค่ะ",
                    "intent": intent,
                    "requiresConfirm": False
                }
            draft_payload = {
                "product_name": product_name,
                "product_price": product_price
            }
            draft = await _create_action_draft(
                session,
                shop.shop_id,
                payload.userId,
                "create_product",
                draft_payload
            )
            reply = (
                f"สรุป: เพิ่มสินค้า \"{product_name}\" ราคา {product_price} บาท "
                f"ยืนยันไหมคะ?"
            )
            return {
                "reply": reply,
                "intent": "create_product",
                "requiresConfirm": True,
                "draftId": draft.draft_id
            }

        if intent == "remove_product":
            if not product_name:
                return {
                    "reply": "รบกวนบอกชื่อสินค้าที่ต้องการลบด้วยค่ะ",
                    "intent": intent,
                    "requiresConfirm": False
                }
            draft_payload = {
                "product_name": product_name
            }
            draft = await _create_action_draft(
                session,
                shop.shop_id,
                payload.userId,
                "remove_product",
                draft_payload
            )
            reply = f"สรุป: ลบสินค้า \"{product_name}\" ใช่ไหมคะ?"
            return {
                "reply": reply,
                "intent": "remove_product",
                "requiresConfirm": True,
                "draftId": draft.draft_id
            }

    # Default: AI reply using shop knowledge
    reply = await ai_handler.generate_shop_reply(session, shop, payload.message)
    return {
        "reply": reply,
        "intent": "unknown",
        "requiresConfirm": False
    }


@app.post("/ai/upload")
async def ai_upload(
    shopId: str = Form(...),
    file: UploadFile = File(...),
    token: Dict[str, Any] = Depends(_verify_jwt),
    session: AsyncSession = Depends(get_session)
):
    if shopId != token.get("shop_id"):
        raise HTTPException(status_code=403, detail="Invalid shop context")

    if not file:
        raise HTTPException(status_code=400, detail="Missing file")

    statement = select(Shop).where(Shop.shop_id == shopId)
    result = await session.execute(statement)
    shop = result.scalar_one_or_none()
    if not shop:
        raise HTTPException(status_code=404, detail="Shop not found")

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Empty file")

    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in {".jpg", ".jpeg", ".png", ".webp"}:
        ext = ".jpg"

    date_path = datetime.utcnow().strftime("%Y/%m/%d")
    line_service = get_line_service()
    shop_slug = line_service._slugify(shop.name)
    object_name = f"uploads/{shop_slug}/{date_path}/{uuid.uuid4().hex}{ext}"

    content_type = file.content_type or "image/jpeg"
    url = line_service._upload_image_to_gcs(content, object_name, content_type=content_type)
    if not url:
        raise HTTPException(status_code=500, detail="Upload failed")

    return {"url": url}


@app.post("/ai/confirm")
async def ai_confirm(
    payload: AIConfirmRequest,
    token: Dict[str, Any] = Depends(_verify_jwt),
    session: AsyncSession = Depends(get_session)
):
    statement = select(AIActionDraft).where(AIActionDraft.draft_id == payload.draftId)
    result = await session.execute(statement)
    draft = result.scalar_one_or_none()

    if not draft:
        raise HTTPException(status_code=404, detail="Draft not found")

    if draft.shop_id != token.get("shop_id") or draft.user_id != token.get("user_id"):
        raise HTTPException(status_code=403, detail="Invalid draft context")

    if draft.expires_at < datetime.utcnow():
        raise HTTPException(status_code=400, detail="Draft expired")

    if not payload.confirm:
        log = AIActionLog(
            shop_id=draft.shop_id,
            user_id=draft.user_id,
            action_type=draft.action_type,
            status="rejected",
            payload=draft.payload
        )
        session.add(log)
        await session.delete(draft)
        await session.commit()
        return {"success": True, "status": "rejected"}

    if draft.action_type == "create_product":
        product = Product(
            shop_id=draft.shop_id,
            name=draft.payload.get("product_name", "สินค้า"),
            price=float(draft.payload.get("product_price", 0)),
            stock=0,
            is_active=True,
            attributes={},
            description_text=None,
        )
        session.add(product)
        await session.commit()

    elif draft.action_type == "remove_product":
        product_name = draft.payload.get("product_name")
        if not product_name:
            raise HTTPException(status_code=400, detail="Missing product name")
        prod_stmt = select(Product).where(
            Product.shop_id == draft.shop_id,
            Product.name == product_name
        )
        prod_result = await session.execute(prod_stmt)
        product = prod_result.scalar_one_or_none()
        if not product:
            raise HTTPException(status_code=404, detail="Product not found")
        product.is_active = False
        session.add(product)
        await session.commit()

    log = AIActionLog(
        shop_id=draft.shop_id,
        user_id=draft.user_id,
        action_type=draft.action_type,
        status="confirmed",
        payload=draft.payload
    )
    session.add(log)
    await session.delete(draft)
    await session.commit()

    return {"success": True, "status": "confirmed"}


@app.get("/ai/shops")
async def ai_shops(
    token: Dict[str, Any] = Depends(_verify_jwt),
    session: AsyncSession = Depends(get_session),
):
    user_id = token.get("user_id")
    if not user_id:
        raise HTTPException(status_code=400, detail="Missing user_id")

    statement = (
        select(ShopMember, Shop)
        .join(Shop, Shop.shop_id == ShopMember.shop_id)
        .where(ShopMember.user_id == user_id)
        .where(ShopMember.auth_provider == "line")
        .order_by(ShopMember.created_at.desc())
    )
    result = await session.execute(statement)
    rows = result.all()
    shops = [
        {
            "shopId": shop.shop_id,
            "shopName": shop.name,
            "role": member.role,
        }
        for member, shop in rows
    ]
    return {
        "shops": shops,
        "selectedShopId": token.get("shop_id"),
    }


async def process_webhook_background(
    event_data: Dict[str, Any],
    destination: str
):
    """
    Background task to process LINE webhook event.
    
    Args:
        event_data: Parsed webhook event
        destination: LINE bot user ID
        session: Database session
    """
    line_service = get_line_service()

    try:
        async with get_db_session() as session:
            # Find shop by destination
            shop = await line_service.find_shop_by_destination(session, destination)

            if not shop:
                logger.warning(f"Shop not found for destination: {destination}")
                return

            # Process based on event type
            event_type = event_data.get("type")

            if event_type == "message":
                message_type = event_data.get("message", {}).get("type")
                
                if message_type in {"text", "image", "location"}:
                    # Process text message
                    await line_service.process_message_event(session, shop, event_data)
                else:
                    logger.info(f"Ignoring non-text message: {message_type}")

            elif event_type == "postback":
                # Handle postback actions (e.g., intake confirmation/edit)
                await line_service.process_postback_event(session, shop, event_data)

            elif event_type == "follow":
                # User followed the bot
                log_with_context(
                    logger,
                    "info",
                    "User followed bot",
                    shop_id=shop.shop_id,
                    user_id=event_data.get("source", {}).get("userId")
                )
                line_user_id = event_data.get("source", {}).get("userId")
                channel_access_token = (
                    shop.line_config.get("channelAccessToken")
                    if shop.line_config
                    else None
                )

                if line_user_id and channel_access_token:
                    await line_service.upsert_customer(
                        session,
                        shop.shop_id,
                        line_user_id,
                        channel_access_token
                    )
                else:
                    logger.warning(
                        "Missing line_user_id or channel_access_token for follow event"
                    )

                await line_service.send_welcome_message(
                    shop,
                    event_data.get("replyToken")
                )

            elif event_type == "unfollow":
                # User unfollowed the bot
                log_with_context(
                    logger,
                    "info",
                    "User unfollowed bot",
                    shop_id=shop.shop_id,
                    user_id=event_data.get("source", {}).get("userId")
                )

            else:
                logger.info(f"Ignoring event type: {event_type}")

    except Exception as e:
        log_with_context(
            logger,
            "error",
            f"Error in background processing: {str(e)}",
            destination=destination,
            error=str(e)
        )


@app.post("/webhook")
async def webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_session)
):
    """
    LINE webhook endpoint.
    Implements "fire and forget" pattern - returns 200 OK immediately,
    processes events in background.
    
    Flow:
    1. Receive request and extract signature
    2. Parse body to identify shop
    3. Validate signature with shop's channel secret
    4. Return 200 OK immediately
    5. Process event in background (save to DB, publish to Pub/Sub, AI reply)
    """
    try:
        # Get signature from headers
        signature = request.headers.get("X-Line-Signature")
        if not signature:
            logger.warning("Missing X-Line-Signature header")
            raise HTTPException(status_code=400, detail="Missing signature")
        
        # Read body as bytes
        body = await request.body()
        
        # Parse JSON to get destination (bot user ID)
        try:
            body_json = json.loads(body.decode('utf-8'))
        except json.JSONDecodeError:
            logger.error("Invalid JSON in webhook body")
            raise HTTPException(status_code=400, detail="Invalid JSON")
        
        destination = body_json.get("destination")
        if not destination:
            logger.warning("Missing destination in webhook body")
            raise HTTPException(status_code=400, detail="Missing destination")
        
        # Find shop by destination
        line_service = get_line_service()
        shop = await line_service.find_shop_by_destination(session, destination)
        
        if not shop:
            logger.warning(f"Shop not found for destination: {destination}")
            raise HTTPException(status_code=404, detail="Shop not found")
        
        # Get channel secret from shop config
        channel_secret = shop.line_config.get("channelSecret")
        if not channel_secret:
            logger.error(f"Missing channel secret for shop: {shop.shop_id}")
            raise HTTPException(status_code=500, detail="Invalid shop configuration")
        
        # Validate signature
        if not line_service.validate_signature(body, signature, channel_secret):
            logger.warning(f"Invalid signature for shop: {shop.shop_id}")
            raise HTTPException(status_code=400, detail="Invalid signature")
        
        log_with_context(
            logger,
            "info",
            "Webhook received and validated",
            shop_id=shop.shop_id,
            destination=destination,
            events_count=len(body_json.get("events", []))
        )
        
        # Process each event in background
        for event_data in body_json.get("events", []):
            background_tasks.add_task(
                process_webhook_background,
                event_data,
                destination
            )
        
        # Return 200 OK immediately (critical for LINE platform)
        return JSONResponse(content={"status": "ok"}, status_code=200)
    
    except HTTPException:
        raise
    except Exception as e:
        log_with_context(
            logger,
            "error",
            f"Unexpected error in webhook: {str(e)}",
            error=str(e)
        )
        raise HTTPException(status_code=500, detail="Internal server error")


@app.get("/")
async def root():
    """Root endpoint."""
    return {
        "service": "MIA-Agent (Server A)",
        "description": "LINE Webhook Gateway with RAG-powered AI",
        "version": "1.0.0",
        "status": "running"
    }


if __name__ == "__main__":
    import uvicorn
    
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=settings.environment == "development",
        log_level=settings.log_level.lower()
    )
