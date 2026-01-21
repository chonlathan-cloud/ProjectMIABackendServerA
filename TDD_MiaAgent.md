# 📘 Master TDD: MIA-Agent (Server A)

**Version:** 2.1 (Implementation Ready)
**Tech Stack:** Python 3.11+, FastAPI, Line Bot SDK (v3), SQLModel (AsyncPG), Google Pub/Sub, Vertex AI, pgvector

## 1. Project Structure

โครงสร้างไฟล์ที่ AI ควรสร้างให้ (ต้องล้อไปกับ Server B เพื่อความไม่งง):

```
mia-agent/
├── requirements.txt          # Dependencies list
├── .env                      # Config: DB_URL, GCP_CREDENTIALS
├── main.py                   # Entry point, Webhook Route
├── src/
│   ├── config.py             # Env loading
│   ├── database.py           # Async Database Connection (Copy from Server B)
│   ├── models.py             # Data Models (Copy from Server B - Must be identical)
│   ├── services/
│   │   ├── line_service.py   # Signature validation & Reply logic
│   │   ├── ai_handler.py     # RAG Logic (Vector Search + Gemini)
│   │   ├── pubsub_publisher.py # Publisher to Server B
│   │   └── vector_db.py      # Helper for pgvector search
│   └── utils/
│       └── logger.py         # Structured logging

```

## 2. Database Models (`src/models.py`)

**กฎเหล็ก:** ต้องเหมือนกับ Server B 100% (เพราะใช้ DB ก้อนเดียวกัน)

- **Tables:** `Shop`, `Product` (Vector), `ShopKnowledge` (Vector), `Customer`, `ChatEvent`, `Order`.
- **Important:** Server A ทำหน้าที่เป็น **ผู้เขียน (Writer)** หลักของตาราง `ChatEvent` และ `Customer` และเป็น **ผู้อ่าน (Reader)** หลักของ `Product` และ `ShopKnowledge` เพื่อทำ RAG

## 3. Core Logic & Workflow

### ⚡ 3.1 Webhook Endpoint (`main.py`)

**Endpoint:** `POST /webhook`**Concept:** "Fire and Forget" (รีบรับ รีบตอบ 200 OK แล้วไปทำต่อหลังบ้าน)

**Detailed Logic:**

1. **Receive Request:** รับ Headers (`X-Line-Signature`) และ Body เป็น Bytes.
2. **Identify Shop (Crucial):**
- Parse Body เพื่อหา `destination` (LINE Bot User ID).
- Query ตาราง `shops` เพื่อหาว่า Bot ID นี้คือร้านไหน (`shop_id`).
- ดึง `channel_secret` และ `channel_access_token` ของร้านนั้นมาใช้งาน.
1. **Validate Signature:** ใช้ `channel_secret` ที่ดึงมา ตรวจสอบว่า Request มาจาก LINE จริง.
2. **Enqueue Task:** ส่ง Event object ไปเข้า `BackgroundTasks` ของ FastAPI.
3. **Return 200 OK:** ทันที! (ห้ามรอ AI คิดเสร็จ ไม่งั้น LINE จะ Time out).

### ⚙️ 3.2 Background Processing (`src/services/line_service.py`)

ฟังก์ชันที่จะรันหลังจากคืนค่า 200 OK ไปแล้ว:

**Step 1: Upsert Customer**

- ดึง `userId` จาก Event.
- เช็คในตาราง `Customer`:
- ถ้ามี: Update `last_active_at`.
- ถ้าไม่มี: เรียก LINE API `get_profile` แล้ว Insert คนใหม่ลง DB.

**Step 2: Persist User Message**

- Insert ลงตาราง `ChatEvent` (`role='user'`, `content=text`).

**Step 3: Sync to Server 2 (Pub/Sub)**

- เรียก `pubsub_publisher.publish()`
- **Payload:** `{ "shop_id": "...", "customer_id": "...", "role": "user", "content": "..." }`
- *ผลลัพธ์:* หน้าเว็บ Inbox ของเจ้าของร้านจะเด้งทันที (ผ่าน Server 2).

**Step 4: AI Processing (The Brain)**

- ตรวจสอบ `shop.ai_settings`: ถ้า `enabled=True` ให้เรียก `ai_handler.process_reply()`.

---

### 🧠 3.3 AI & RAG Logic (`src/services/ai_handler.py`)

นี่คือส่วนที่ทำให้ Agent ฉลาด (Natural & Context-Aware):

1. **Retrieve Context (RAG):**
- นำข้อความลูกค้าไปทำ Embedding (Vertex AI `text-embedding-004`).
- Query ตาราง `Product` และ `ShopKnowledge` ด้วย **Cosine Similarity** (`embedding` column).
- คัดเลือกมาเฉพาะ 3-5 รายการที่เกี่ยวข้องที่สุด.
1. **Retrieve History:**
- ดึง 5 ข้อความล่าสุดจาก `ChatEvent` ของลูกค้ารายนี้ (เพื่อให้คุยรู้เรื่องต่อเนื่อง).
1. **Construct Prompt:**

```
System: You are a helpful assistant for shop "{shop_name}".
Context (Inventory/Knowledge): {rag_results}
Customer History: {chat_history}
User Input: {current_message}
Task: Reply naturally in Thai. If user wants to buy, guide them.

```

1. **Generate & Reply:**
- เรียก Vertex AI (`gemini-1.5-pro`).
- ได้รับคำตอบ -> ส่งกลับหาลูกค้าผ่าน `line_bot_api.reply_message`.
- **สำคัญ:** Insert คำตอบลง `ChatEvent` (`role='assistant'`) และ Publish ลง Pub/Sub (เพื่อให้หน้าเว็บเห็นว่าบอทตอบอะไรไป).

---

## 4. Dependencies List (`requirements.txt`)

```
fastapi==0.109.0
uvicorn[standard]==0.27.0
sqlmodel==0.0.14
asyncpg==0.29.0
line-bot-sdk==3.9.0  # ใช้ v3 ตัวล่าสุด
google-cloud-pubsub==2.19.0
google-cloud-aiplatform==1.38.0
pgvector==0.2.4
python-dotenv==1.0.0
pydantic-settings==2.1.0

```

---

## 5. Environment Variables (`.env`)

```
# Database (Same as Server 2)
DB_URL=postgresql+asyncpg://user:password@localhost:5432/mia_db

# Google Cloud
GOOGLE_APPLICATION_CREDENTIALS=./service-account-key.json
GOOGLE_CLOUD_PROJECT=your-project-id

# Pub/Sub (Topic เดียวกับที่ Server 2 Subscribe)
PUBSUB_TOPIC_INCOMING=line-incoming-events

# Vertex AI
VERTEX_AI_LOCATION=us-central1

```

---

## 6. คำสั่ง (Prompt) สำหรับสั่ง AI
> "Act as a Senior Backend Engineer. Use the attached TDD to generate a production-ready FastAPI project for 'MIA-Agent' (Server A).
Goal: Build a high-performance LINE Webhook Gateway that handles chat, saves to DB, syncs with Pub/Sub, and uses RAG/AI to reply.


### **📄 Technical Design Document: MIA-Agent (Server A)**

**Role:** LINE Gateway & Real-time Intelligence
**Tech Stack:** Python 3.11+, FastAPI, Line Bot SDK (v3), Google Pub/Sub, Vertex AI, SQLModel (AsyncPG), pgvector

#### **1. Core Responsibility**

This server acts as the "Frontline Gateway." It must handle high concurrency traffic from LINE Webhooks 24/7 without crashing. Its primary job is to acknowledge requests immediately (return 200 OK) and process logic in the background.

#### **2. API Endpoints**

**`POST /webhook`**

* **Input:** HTTP Request from LINE Platform (JSON body + Headers).
* **Logic Flow:**
1. **Validate Signature:** Verify the `X-Line-Signature` header using the Channel Secret retrieved from the `shops` database table.
2. **Parse Event:** Use the LINE Bot SDK to parse the body into event objects (MessageEvent, FollowEvent, PostbackEvent).
3. **Ack Immediately:** Return `200 OK` to LINE **immediately** (do not wait for AI generation). Use FastAPI `BackgroundTasks` for the rest.
4. **Async Background Processing:**
* **Step A (Persist):** Save the incoming user message to the `chat_events` table (Role: 'user').
* **Step B (Sync):** Publish the raw event payload to **Google Pub/Sub** (Topic: `line-incoming-events`) so Server 2 can stream it to the web dashboard.
* **Step C (AI Reply):**
* Check the shop's configuration (`shops.ai_settings`).
* **If AI is enabled:** Call the internal function `generate_ai_reply(user_msg, shop_id)`.
* **RAG (Retrieval-Augmented Generation):** Query the `products` and `shop_knowledge` tables using `pgvector` to find relevant context.
* **Generate:** Call Vertex AI (Gemini) with the retrieved context.
* **Reply:** Send the AI-generated response back to the user via `line_bot_api.reply_message`.
* **Persist Reply:** Save the AI's response to `chat_events` (Role: 'assistant').







#### **3. Key Modules & Services**

* **`src/services/line_service.py` (LineHandler):**
* Wrapper for LINE Bot SDK v3.
* Handles webhook signature validation.
* Manages event parsing and dispatching to background tasks.


* **`src/services/vector_db.py` (VectorSearchService):**
* Connects to PostgreSQL using SQLModel/AsyncPG.
* Performs vector similarity searches on `products` and `shop_knowledge` tables using `pgvector`.


* **`src/services/ai_handler.py` (GeminiClient):**
* Manages the Vertex AI connection.
* Constructs the system prompt with RAG context.
* Generates chat completions using the Gemini model.


* **`src/services/pubsub_publisher.py`:**
* Async client for Google Cloud Pub/Sub.
* Publishes incoming events to the `line-incoming-events` topic.



#### **4. Database & Models (Shared)**

* **IMPORTANT:** This server shares the **exact same database** as Server B (MIA-Core).
* **Models:** You must replicate the SQLModel classes for `Shop`, `Customer`, `ChatEvent`, `Product`, and `ShopKnowledge` exactly as they exist in Server B to ensure compatibility.

---

**Action:**
Please generate the complete project structure and source code, starting with `main.py`, `src/models.py` (with pgvector support), and `src/services/line_service.py`.