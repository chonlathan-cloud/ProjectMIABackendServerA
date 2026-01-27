"""
Database models shared with Server B (MIA-Core).
CRITICAL: These models must remain 100% identical to Server B.
"""
from sqlmodel import SQLModel, Field, Column, JSON
from pgvector.sqlalchemy import Vector
from typing import Optional, Dict, Any, List
from datetime import datetime
import uuid


# ============================================================================
# SQLModel Table Definitions (Database Tables)
# ============================================================================

class Shop(SQLModel, table=True):
    """Store/Shop table - represents a business owned by a user."""
    __tablename__ = "shops"
    
    shop_id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    owner_uid: str = Field(index=True)  # Firebase UID of the owner
    name: str
    tier: str = Field(default="free")  # free, pro, enterprise
    line_config: Optional[Dict[str, Any]] = Field(default=None, sa_column=Column(JSON))
    business_profile: Optional[Dict[str, Any]] = Field(default=None, sa_column=Column(JSON))
    ai_settings: Optional[Dict[str, Any]] = Field(default=None, sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class ShopSite(SQLModel, table=True):
    """Website configuration for shops."""
    __tablename__ = "shop_sites"
    
    site_id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    shop_id: str = Field(foreign_key="shops.shop_id", index=True)
    config_json: Dict[str, Any] = Field(sa_column=Column(JSON))
    status: str = Field(default="draft")
    slug: Optional[str] = Field(default=None, unique=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class Customer(SQLModel, table=True):
    """LINE customer profiles."""
    __tablename__ = "customers"
    
    customer_id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    shop_id: str = Field(foreign_key="shops.shop_id", index=True)
    line_user_id: str = Field(index=True)
    display_name: Optional[str] = None
    picture_url: Optional[str] = None
    last_active_at: datetime = Field(default_factory=datetime.utcnow)
    created_at: datetime = Field(default_factory=datetime.utcnow)


class ChatEvent(SQLModel, table=True):
    """Chat conversation history."""
    __tablename__ = "chat_events"
    
    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    shop_id: str = Field(foreign_key="shops.shop_id", index=True)
    customer_id: str = Field(foreign_key="customers.customer_id", index=True)
    role: str  # 'user' or 'assistant'
    content: str
    timestamp: datetime = Field(default_factory=datetime.utcnow, index=True)


class OnboardingSession(SQLModel, table=True):
    """Onboarding/intake session for collecting Zone1/Zone2 data."""
    __tablename__ = "onboarding_sessions"

    session_id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    shop_id: str = Field(foreign_key="shops.shop_id", index=True)
    line_user_id: str = Field(index=True)
    status: str = Field(default="zone1_collecting")  # zone1_collecting | awaiting_confirm | zone2_collecting | completed
    zone: int = Field(default=1)  # 1 or 2
    current_step: int = Field(default=1)
    collected_data: Dict[str, Any] = Field(default={}, sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class Order(SQLModel, table=True):
    """Order tracking (read-only for Server A)."""
    __tablename__ = "orders"
    
    order_id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    shop_id: str = Field(foreign_key="shops.shop_id", index=True)
    customer_id: Optional[str] = Field(default=None, foreign_key="customers.customer_id")
    total_amount: float
    status: str = Field(default="pending")
    payment_proof_url: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class Product(SQLModel, table=True):
    """Product catalog with vector embeddings for RAG."""
    __tablename__ = "products"
    
    product_id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    shop_id: str = Field(foreign_key="shops.shop_id", index=True)
    name: str
    price: float = Field(default=0.0)
    stock: int = Field(default=0)
    is_active: bool = Field(default=True)
    attributes: Dict[str, Any] = Field(default={}, sa_column=Column(JSON))
    description_text: Optional[str] = None
    embedding: Optional[List[float]] = Field(default=None, sa_column=Column(Vector(768)))
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class ShopKnowledge(SQLModel, table=True):
    """Knowledge base (FAQ, policies) with vector embeddings for RAG."""
    __tablename__ = "shop_knowledge"
    
    doc_id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    shop_id: str = Field(foreign_key="shops.shop_id", index=True)
    type: str  # 'faq', 'policy', 'guide', etc.
    content: str
    embedding: Optional[List[float]] = Field(default=None, sa_column=Column(Vector(768)))
    created_at: datetime = Field(default_factory=datetime.utcnow)


class ShopMember(SQLModel, table=True):
    """Shop members for multi-user access (owner/staff)."""
    __tablename__ = "shop_members"

    member_id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    shop_id: str = Field(foreign_key="shops.shop_id", index=True)
    user_id: str = Field(index=True)
    role: str = Field(default="staff")  # owner | staff
    auth_provider: str = Field(default="firebase")  # firebase | line
    created_at: datetime = Field(default_factory=datetime.utcnow)


class AIActionDraft(SQLModel, table=True):
    """Draft actions awaiting user confirmation."""
    __tablename__ = "ai_action_drafts"

    draft_id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    shop_id: str = Field(foreign_key="shops.shop_id", index=True)
    user_id: str = Field(index=True)
    action_type: str
    payload: Dict[str, Any] = Field(default={}, sa_column=Column(JSON))
    expires_at: datetime
    created_at: datetime = Field(default_factory=datetime.utcnow)


class AIActionLog(SQLModel, table=True):
    """Audit log for AI write actions."""
    __tablename__ = "ai_action_logs"

    action_id: str = Field(default_factory=lambda: str(uuid.uuid4()), primary_key=True)
    shop_id: str = Field(foreign_key="shops.shop_id", index=True)
    user_id: str = Field(index=True)
    action_type: str
    status: str  # draft | confirmed | rejected | failed
    payload: Dict[str, Any] = Field(default={}, sa_column=Column(JSON))
    created_at: datetime = Field(default_factory=datetime.utcnow)
