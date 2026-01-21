"""
Google Cloud Pub/Sub publisher for syncing events to Server B.
Publishes chat events to allow real-time web dashboard updates.
"""
import json
from typing import Dict, Any, Optional
from google.cloud import pubsub_v1
from google.api_core import retry

from src.config import settings
from src.utils.logger import setup_logger, log_with_context

logger = setup_logger(__name__, settings.log_level)


class PubSubPublisher:
    """Async publisher for Google Cloud Pub/Sub."""
    
    def __init__(self):
        """Initialize Pub/Sub publisher client."""
        self.publisher = pubsub_v1.PublisherClient()
        self.topic_path = self.publisher.topic_path(
            settings.google_cloud_project,
            settings.pubsub_topic_incoming
        )
        logger.info(f"Pub/Sub publisher initialized for topic: {self.topic_path}")
    
    async def publish_chat_event(
        self,
        shop_id: str,
        customer_id: str,
        role: str,
        content: str,
        event_id: Optional[str] = None
    ) -> str:
        """
        Publish a chat event to Pub/Sub for Server B to consume.
        
        Args:
            shop_id: Shop identifier
            customer_id: Customer identifier
            role: Message role ('user' or 'assistant')
            content: Message content
            event_id: Optional event ID for tracking
        
        Returns:
            Message ID from Pub/Sub
        """
        payload: Dict[str, Any] = {
            "shop_id": shop_id,
            "customer_id": customer_id,
            "role": role,
            "content": content,
        }
        
        if event_id:
            payload["event_id"] = event_id
        
        # Convert to JSON bytes
        data = json.dumps(payload).encode("utf-8")
        
        try:
            # Publish message (with retry)
            future = self.publisher.publish(
                self.topic_path,
                data,
                origin="server-a",
                event_type="chat_message"
            )
            
            # Wait for publish to complete
            message_id = future.result(timeout=5.0)
            
            log_with_context(
                logger,
                "info",
                "Published chat event to Pub/Sub",
                shop_id=shop_id,
                customer_id=customer_id,
                role=role,
                message_id=message_id
            )
            
            return message_id
            
        except Exception as e:
            log_with_context(
                logger,
                "error",
                f"Failed to publish to Pub/Sub: {str(e)}",
                shop_id=shop_id,
                customer_id=customer_id,
                error=str(e)
            )
            raise
    
    def close(self):
        """Close the publisher client."""
        # Pub/Sub publisher doesn't need explicit closing in v2+
        pass


# Global publisher instance
_publisher: Optional[PubSubPublisher] = None


def get_pubsub_publisher() -> PubSubPublisher:
    """Get or create the global Pub/Sub publisher instance."""
    global _publisher
    if _publisher is None:
        _publisher = PubSubPublisher()
    return _publisher
