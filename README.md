# 🤖 MIA-Agent (Server A)

**LINE Webhook Gateway with RAG-Powered AI Responses**

Production-ready FastAPI application that handles LINE messaging webhooks, provides intelligent AI responses using Retrieval-Augmented Generation (RAG), and syncs events with Server B for real-time dashboard updates.

## 🏗️ Architecture Overview

```
LINE Platform → Webhook → Server A (This) → AI Response
                    ↓
              Pub/Sub → Server B (Dashboard)
                    ↓
            Shared PostgreSQL Database
```

### Core Responsibilities

- **Webhook Gateway**: Receive and validate LINE webhook requests
- **Customer Management**: Track and update LINE user profiles
- **RAG Intelligence**: Context-aware responses using product catalog and knowledge base
- **Real-time Sync**: Publish events to Server B via Google Pub/Sub
- **Multi-tenant**: Support multiple shops with isolated configurations

## 📁 Project Structure

```
mia-agent/
├── main.py                          # FastAPI application entry point
├── requirements.txt                 # Python dependencies
├── .env.example                     # Environment template
├── .env                            # Your configuration (create from .env.example)
└── src/
    ├── config.py                   # Settings management
    ├── database.py                 # Async database connection
    ├── models.py                   # SQLModel definitions (shared with Server B)
    ├── services/
    │   ├── line_service.py        # LINE Bot SDK integration
    │   ├── ai_handler.py          # Vertex AI + RAG logic
    │   ├── vector_db.py           # pgvector similarity search
    │   └── pubsub_publisher.py    # Google Cloud Pub/Sub client
    └── utils/
        └── logger.py              # Structured JSON logging
```

## 🚀 Quick Start

### Prerequisites

- Python 3.11+
- PostgreSQL 14+ with pgvector extension
- Google Cloud Project with:
  - Vertex AI API enabled
  - Pub/Sub API enabled
  - Service account with appropriate permissions
- LINE Messaging API channel

### Installation

1. **Clone and navigate to project**
   ```bash
   cd /path/to/ServerA_MiaAgent
   ```

2. **Create virtual environment**
   ```bash
   python3 -m venv venv
   source venv/bin/activate  # On Windows: venv\Scripts\activate
   ```

3. **Install dependencies**
   ```bash
   pip install -r requirements.txt
   ```

4. **Configure environment**
   ```bash
   cp .env.example .env
   # Edit .env with your actual credentials
   ```

5. **Set up database**
   ```sql
   -- Connect to PostgreSQL and run:
   CREATE EXTENSION IF NOT EXISTS vector;
   ```

6. **Run the application**
   ```bash
   python main.py
   ```

   The server will start at `http://0.0.0.0:8000`

## ⚙️ Configuration

### Environment Variables

Edit `.env` file with your configuration:

```bash
# Database (shared with Server B)
DB_URL=postgresql+asyncpg://user:password@localhost:5432/mia_db

# Google Cloud Platform
GOOGLE_APPLICATION_CREDENTIALS=./service-account-key.json
GOOGLE_CLOUD_PROJECT=your-project-id

# Pub/Sub Topic (Server B subscribes to this)
PUBSUB_TOPIC_INCOMING=line-incoming-events

# Vertex AI
VERTEX_AI_LOCATION=us-central1
VERTEX_AI_EMBEDDING_MODEL=text-embedding-004
VERTEX_AI_CHAT_MODEL=gemini-1.5-pro

# Application
LOG_LEVEL=INFO
ENVIRONMENT=development
```

### Database Schema

**Critical**: Database models must be **100% identical** to Server B. Both servers share the same PostgreSQL database.

Key tables:
- `shops` - Shop configurations with LINE credentials in `line_config` JSON field
- `customers` - LINE user profiles
- `chat_events` - Conversation history
- `products` - Product catalog with 768-dim embeddings
- `shop_knowledge` - FAQ/knowledge base with 768-dim embeddings

## 🔌 API Endpoints

### `POST /webhook`

LINE webhook endpoint. Implements "fire and forget" pattern:

1. Validates signature using shop's `channelSecret`
2. Returns `200 OK` immediately (< 1 second)
3. Processes in background:
   - Upserts customer record
   - Saves message to database
   - Publishes to Pub/Sub
   - Generates AI reply (if enabled)

**Headers:**
- `X-Line-Signature`: LINE signature for validation

**Body:** LINE webhook event JSON

### `GET /health`

Health check endpoint.

**Response:**
```json
{
  "status": "healthy",
  "service": "mia-agent",
  "environment": "development"
}
```

### `GET /`

Root endpoint with service information.

## 🧠 RAG (Retrieval-Augmented Generation)

The AI handler uses a sophisticated RAG pipeline:

1. **Query Embedding**: Convert user message to 768-dim vector using Vertex AI `text-embedding-004`
2. **Vector Search**: Find top 5 relevant products and top 3 knowledge entries using pgvector cosine similarity
3. **Context Assembly**: Combine retrieved context with last 3 chat messages
4. **Prompt Construction**: Build Thai-language prompt with context
5. **Response Generation**: Call Vertex AI Gemini 1.5 Pro for natural response
6. **Persistence**: Save response and publish to Pub/Sub

## 🔐 Security

### Signature Validation

Every webhook request is validated using HMAC-SHA256:

```python
# Extracted from shop.line_config JSON field
channel_secret = shop.line_config.get("channelSecret")
```

Invalid signatures are rejected with `400 Bad Request`.

### Multi-tenant Isolation

Each shop's LINE credentials are stored in the `line_config` JSON field:

```json
{
  "channelSecret": "...",
  "channelAccessToken": "...",
  "botBasicId": "..."
}
```

Shop identification is done by matching webhook `destination` against `line_config.botBasicId`.

## 📊 Logging

Structured JSON logging with correlation IDs for request tracing:

```json
{
  "timestamp": "2026-01-21T07:53:00Z",
  "level": "INFO",
  "logger": "src.services.line_service",
  "message": "Processing message event",
  "correlation_id": "550e8400-e29b-41d4-a716-446655440000",
  "shop_id": "abc123",
  "customer_id": "xyz789"
}
```

## 🚢 Deployment

### Production Checklist

- [ ] Set `ENVIRONMENT=production` in `.env`
- [ ] Use Alembic for database migrations (don't rely on `init_db()`)
- [ ] Configure proper connection pooling for database
- [ ] Set up monitoring and alerting
- [ ] Use a process manager (systemd, supervisor, or Docker)
- [ ] Configure reverse proxy (nginx) with SSL
- [ ] Set up log aggregation (Cloud Logging, ELK, etc.)
- [ ] Configure webhook URL in LINE Developer Console

### Running with Uvicorn

```bash
# Development
uvicorn main:app --reload --host 0.0.0.0 --port 8000

# Production
uvicorn main:app --host 0.0.0.0 --port 8000 --workers 4
```

### Docker Deployment

```dockerfile
FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

## 🧪 Testing

### Manual Testing

1. **Health Check**
   ```bash
   curl http://localhost:8000/health
   ```

2. **Simulate LINE Webhook** (requires valid signature)
   ```bash
   # Use LINE's webhook testing tool in Developer Console
   ```

### Integration Testing

Create test cases for:
- Signature validation
- Shop identification
- Customer upsert
- Message persistence
- Pub/Sub publishing
- AI response generation

## 🐛 Troubleshooting

### Common Issues

**"Shop not found for destination"**
- Verify `line_config.botBasicId` matches webhook `destination`
- Check database connection

**"Invalid signature"**
- Verify `channelSecret` in `line_config` is correct
- Ensure webhook body is not modified

**"Failed to generate embedding"**
- Check Vertex AI API is enabled
- Verify service account has `aiplatform.user` role
- Confirm `GOOGLE_APPLICATION_CREDENTIALS` path is correct

**Pub/Sub publish failures**
- Verify topic exists: `gcloud pubsub topics list`
- Check service account has `pubsub.publisher` role

## 📚 Additional Resources

- [LINE Messaging API Documentation](https://developers.line.biz/en/docs/messaging-api/)
- [Vertex AI Documentation](https://cloud.google.com/vertex-ai/docs)
- [pgvector Documentation](https://github.com/pgvector/pgvector)
- [FastAPI Documentation](https://fastapi.tiangolo.com/)

## 📝 License

Proprietary - MIA Project

---

**Built with ❤️ for intelligent customer engagement**
