"""
Vector database service for RAG (Retrieval-Augmented Generation).
Performs similarity search on products and knowledge base using pgvector.
"""
from typing import List, Dict, Any, Optional
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from vertexai.language_models import TextEmbeddingModel

from src.models import Product, ShopKnowledge
from src.config import settings
from src.utils.logger import setup_logger, log_with_context

logger = setup_logger(__name__, settings.log_level)


class VectorSearchService:
    """Service for vector similarity search using pgvector."""
    
    def __init__(self):
        """Initialize the embedding model."""
        self.embedding_model = TextEmbeddingModel.from_pretrained(
            settings.vertex_ai_embedding_model
        )
        logger.info(f"Vector search service initialized with model: {settings.vertex_ai_embedding_model}")
    
    async def generate_embedding(self, text: str) -> List[float]:
        """
        Generate embedding vector for text using Vertex AI.
        
        Args:
            text: Input text to embed
        
        Returns:
            768-dimensional embedding vector
        """
        try:
            embeddings = self.embedding_model.get_embeddings([text])
            return embeddings[0].values
        except Exception as e:
            logger.error(f"Failed to generate embedding: {str(e)}")
            raise
    
    async def search_products(
        self,
        session: AsyncSession,
        shop_id: str,
        query_text: str,
        limit: int = 5
    ) -> List[Dict[str, Any]]:
        """
        Search for relevant products using vector similarity.
        
        Args:
            session: Database session
            shop_id: Shop identifier
            query_text: User's query text
            limit: Maximum number of results
        
        Returns:
            List of relevant products with similarity scores
        """
        # Generate query embedding
        query_embedding = await self.generate_embedding(query_text)
        
        # Convert embedding to PostgreSQL array format
        embedding_str = "[" + ",".join(map(str, query_embedding)) + "]"
        
        # Perform vector similarity search using cosine distance
        query = text("""
            SELECT 
                product_id,
                name,
                price,
                stock,
                description_text,
                attributes,
                1 - (embedding <=> CAST(:query_embedding AS vector)) as similarity
            FROM products
            WHERE shop_id = :shop_id
                AND is_active = true
                AND embedding IS NOT NULL
            ORDER BY embedding <=> CAST(:query_embedding AS vector)
            LIMIT :limit
        """)
        
        result = await session.execute(
            query,
            {
                "shop_id": shop_id,
                "query_embedding": embedding_str,
                "limit": limit
            }
        )
        
        products = []
        for row in result:
            products.append({
                "product_id": row.product_id,
                "name": row.name,
                "price": row.price,
                "stock": row.stock,
                "description": row.description_text,
                "attributes": row.attributes,
                "similarity": float(row.similarity)
            })
        
        log_with_context(
            logger,
            "info",
            f"Found {len(products)} relevant products",
            shop_id=shop_id,
            query=query_text[:50]
        )
        
        return products
    
    async def search_knowledge(
        self,
        session: AsyncSession,
        shop_id: str,
        query_text: str,
        limit: int = 3
    ) -> List[Dict[str, Any]]:
        """
        Search for relevant knowledge base entries using vector similarity.
        
        Args:
            session: Database session
            shop_id: Shop identifier
            query_text: User's query text
            limit: Maximum number of results
        
        Returns:
            List of relevant knowledge entries with similarity scores
        """
        # Generate query embedding
        query_embedding = await self.generate_embedding(query_text)
        
        # Convert embedding to PostgreSQL array format
        embedding_str = "[" + ",".join(map(str, query_embedding)) + "]"
        
        # Perform vector similarity search
        query = text("""
            SELECT 
                doc_id,
                type,
                content,
                1 - (embedding <=> CAST(:query_embedding AS vector)) as similarity
            FROM shop_knowledge
            WHERE shop_id = :shop_id
                AND embedding IS NOT NULL
            ORDER BY embedding <=> CAST(:query_embedding AS vector)
            LIMIT :limit
        """)
        
        result = await session.execute(
            query,
            {
                "shop_id": shop_id,
                "query_embedding": embedding_str,
                "limit": limit
            }
        )
        
        knowledge = []
        for row in result:
            knowledge.append({
                "doc_id": row.doc_id,
                "type": row.type,
                "content": row.content,
                "similarity": float(row.similarity)
            })
        
        log_with_context(
            logger,
            "info",
            f"Found {len(knowledge)} relevant knowledge entries",
            shop_id=shop_id,
            query=query_text[:50]
        )
        
        return knowledge
    
    async def get_rag_context(
        self,
        session: AsyncSession,
        shop_id: str,
        query_text: str
    ) -> Dict[str, Any]:
        """
        Get combined RAG context from products and knowledge base.
        
        Args:
            session: Database session
            shop_id: Shop identifier
            query_text: User's query text
        
        Returns:
            Dictionary with products and knowledge entries
        """
        products = await self.search_products(session, shop_id, query_text, limit=5)
        knowledge = await self.search_knowledge(session, shop_id, query_text, limit=3)
        
        return {
            "products": products,
            "knowledge": knowledge
        }


# Global service instance
_vector_service: Optional[VectorSearchService] = None


def get_vector_service() -> VectorSearchService:
    """Get or create the global vector search service instance."""
    global _vector_service
    if _vector_service is None:
        _vector_service = VectorSearchService()
    return _vector_service
