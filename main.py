"""
MIA-Agent (Server A) - LINE Webhook Gateway
FastAPI application for handling LINE webhooks with RAG-powered AI responses.
"""
import json
import uuid
from typing import Dict, Any
from fastapi import FastAPI, Request, BackgroundTasks, HTTPException, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from contextlib import asynccontextmanager

from src.config import settings
from src.database import get_session, init_db
from src.services.line_service import get_line_service
from src.utils.logger import setup_logger, set_correlation_id, log_with_context

# Initialize logger
logger = setup_logger(__name__, settings.log_level)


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


async def process_webhook_background(
    event_data: Dict[str, Any],
    destination: str,
    session: AsyncSession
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
        # Find shop by destination
        shop = await line_service.find_shop_by_destination(session, destination)
        
        if not shop:
            logger.warning(f"Shop not found for destination: {destination}")
            return
        
        # Process based on event type
        event_type = event_data.get("type")
        
        if event_type == "message":
            message_type = event_data.get("message", {}).get("type")
            
            if message_type == "text":
                # Process text message
                await line_service.process_message_event(session, shop, event_data)
            else:
                logger.info(f"Ignoring non-text message: {message_type}")
        
        elif event_type == "follow":
            # User followed the bot
            log_with_context(
                logger,
                "info",
                "User followed bot",
                shop_id=shop.shop_id,
                user_id=event_data.get("source", {}).get("userId")
            )
            # Could send welcome message here
        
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
                destination,
                session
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
