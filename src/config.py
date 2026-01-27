"""
Configuration management using Pydantic Settings.
Loads and validates environment variables with type safety.
"""
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""
    
    # Database
    db_url: str
    
    # Google Cloud Platform
    google_application_credentials: str
    google_cloud_project: str
    
    # Pub/Sub
    pubsub_topic_incoming: str = "line-incoming-events"
    
    # Vertex AI
    vertex_ai_location: str = "us-central1"
    vertex_ai_embedding_model: str = "text-embedding-004"
    vertex_ai_chat_model: str = "gemini-1.5-pro"

    # GCS
    gcs_bucket_name: str = "mia_agent"
    
    # Application
    log_level: str = "INFO"
    environment: str = "development"

    # CORS
    cors_origins: str = "http://localhost:5173,http://localhost:5174"

    # JWT
    jwt_secret: str = "change-me"
    jwt_issuer: str = "mia-core"

    # LIFF
    liff_id: Optional[str] = None
    liff_welcome_image_url: Optional[str] = None

    # Web Login
    web_login_url: Optional[str] = None
    signed_link_exp_minutes: int = 60
    
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore"
    )

    @property
    def cors_origins_list(self):
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def liff_url(self) -> Optional[str]:
        if not self.liff_id:
            return None
        return f"https://liff.line.me/{self.liff_id}"


# Global settings instance
settings = Settings()
