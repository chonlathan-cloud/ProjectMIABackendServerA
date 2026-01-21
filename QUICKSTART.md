# 🚀 Quick Start Guide - MIA-Agent (Server A)

## Prerequisites Checklist

- [ ] Python 3.11+ installed
- [ ] PostgreSQL 14+ with pgvector extension
- [ ] Google Cloud Project configured
- [ ] LINE Messaging API channel created
- [ ] Service account JSON key downloaded

## 5-Minute Setup

### 1. Environment Setup (2 minutes)

```bash
# Navigate to project
cd /Users/chonlathansongsri/Documents/company/ProjectMIA/Backend/ServerA_MiaAgent

# Create virtual environment
python3 -m venv venv
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

### 2. Configuration (2 minutes)

```bash
# Copy environment template
cp .env.example .env

# Edit .env with your credentials
# Required fields:
# - DB_URL
# - GOOGLE_APPLICATION_CREDENTIALS
# - GOOGLE_CLOUD_PROJECT
# - PUBSUB_TOPIC_INCOMING
```

### 3. Database Setup (1 minute)

```sql
-- Connect to PostgreSQL
psql -U your_user -d mia_db

-- Enable pgvector extension
CREATE EXTENSION IF NOT EXISTS vector;

-- Verify tables exist (should be created by Server B)
\dt
```

### 4. Run Application

```bash
# Development mode
python main.py

# Or with uvicorn directly
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

### 5. Verify Installation

```bash
# Health check
curl http://localhost:8000/health

# Expected response:
# {"status":"healthy","service":"mia-agent","environment":"development"}
```

## Testing the Webhook

### Option 1: LINE Developer Console
1. Go to LINE Developer Console
2. Navigate to your Messaging API channel
3. Use "Webhook Testing" tool
4. Send test message

### Option 2: Manual cURL (requires valid signature)
```bash
# Note: Signature calculation is complex
# Recommended to use LINE's testing tool instead
```

## Common Issues & Solutions

### "Module not found" errors
```bash
# Ensure virtual environment is activated
source venv/bin/activate

# Reinstall dependencies
pip install -r requirements.txt
```

### "Connection refused" to database
```bash
# Check database is running
pg_isready

# Verify DB_URL in .env
# Format: postgresql+asyncpg://user:password@host:port/database
```

### "Failed to generate embedding"
```bash
# Verify service account has permissions
gcloud projects get-iam-policy YOUR_PROJECT_ID

# Required roles:
# - roles/aiplatform.user
# - roles/pubsub.publisher
```

### "Shop not found for destination"
```bash
# Verify shop exists in database
psql -U user -d mia_db -c "SELECT shop_id, name, line_config FROM shops;"

# Check line_config has botBasicId matching webhook destination
```

## Project Structure Reference

```
ServerA_MiaAgent/
├── main.py                      # ⭐ Start here
├── requirements.txt             # Dependencies
├── .env                        # Your config (create from .env.example)
├── .env.example                # Config template
├── README.md                   # Full documentation
└── src/
    ├── config.py               # Settings
    ├── database.py             # DB connection
    ├── models.py               # Database models
    ├── services/
    │   ├── line_service.py    # LINE Bot logic
    │   ├── ai_handler.py      # AI/RAG engine
    │   ├── vector_db.py       # Vector search
    │   └── pubsub_publisher.py # Pub/Sub sync
    └── utils/
        └── logger.py          # Logging
```

## Key Endpoints

- `GET /` - Service info
- `GET /health` - Health check
- `POST /webhook` - LINE webhook (configure in LINE Developer Console)

## Next Steps

1. ✅ Complete environment setup
2. ✅ Test health endpoint
3. ✅ Configure LINE webhook URL
4. ✅ Test with real LINE messages
5. ✅ Monitor logs for errors
6. ✅ Deploy to production

## Getting Help

- **Full Documentation**: See [README.md](file:///Users/chonlathansongsri/Documents/company/ProjectMIA/Backend/ServerA_MiaAgent/README.md)
- **Implementation Details**: See walkthrough.md
- **LINE API Docs**: https://developers.line.biz/en/docs/messaging-api/
- **Vertex AI Docs**: https://cloud.google.com/vertex-ai/docs

---

**Ready to handle LINE webhooks with AI-powered responses! 🤖**
