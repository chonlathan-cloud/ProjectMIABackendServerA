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
    
    # Application
    log_level: str = "INFO"
    environment: str = "development"
    
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore"
    )


# Global settings instance
settings = Settings()
