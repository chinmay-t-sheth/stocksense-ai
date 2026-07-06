---
title: StockSense AI
emoji: 📈
colorFrom: blue
colorTo: green
sdk: docker
pinned: false
---

# StockSense AI

Production-grade AI stock research agent for NSE-listed Indian equities. Ask questions in natural language — get grounded answers with live market data, confidence scoring, and streaming responses.

## Live Demo

🚀 [https://huggingface.co/spaces/chinmay-t-sheth/stocksense-ai](https://huggingface.co/spaces/chinmay-t-sheth/stocksense-ai)

## Architecture

```
User Query
    │
    ▼
┌─────────────────────────────────────────────────────────┐
│  FastAPI Backend (async, rate limited, JWT auth)        │
└─────────────────────────┬───────────────────────────────┘
                          │
           ┌──────────────▼──────────────┐
           │     Redis Cache (TTL 5min)  │
           │     Cache hit → return      │
           └──────────────┬──────────────┘
                          │ cache miss
                          ▼
┌─────────────────────────────────────────────────────────┐
│                  LangGraph Agent                        │
│                                                         │
│  ┌─────────┐  ┌─────────┐  ┌──────────┐  ┌─────────┐  │
│  │Planner  │→ │Fetcher  │→ │Retriever │→ │Answerer │  │
│  │Classify │  │yfinance │  │BM25 +    │  │Groq LLM │  │
│  │query    │  │Screener │  │Semantic  │  │Llama 70B│  │
│  │type     │  │Postgres │  │Reranking │  │Stream   │  │
│  └─────────┘  └─────────┘  └──────────┘  └─────────┘  │
└─────────────────────────┬───────────────────────────────┘
                          │
           ┌──────────────▼──────────────┐
           │     Evaluator               │
           │     Grounding + Confidence  │
           └──────────────┬──────────────┘
                          │
           ┌──────────────▼──────────────┐
           │     PostgreSQL              │
           │     Log query + latency     │
           └─────────────────────────────┘
```

## Tech Stack

| Layer | Technology | Role |
|---|---|---|
| Agent orchestration | LangGraph | 4-node graph with conditional routing |
| LLM | Groq — Llama 3.3 70B | Answer generation with SSE streaming |
| Embeddings | HuggingFace sentence-transformers | all-MiniLM-L6-v2 local embeddings |
| Vector store | ChromaDB | 200 chunks across 50 NSE stocks |
| Keyword search | BM25 (rank-bm25) | Exact term matching |
| Re-ranking | CrossEncoder ms-marco-MiniLM-L-6-v2 | Relevance re-scoring |
| Query cache | Redis TTL cache | 5-min distributed cache, zero repeat API cost |
| Stock cache | PostgreSQL + SQLAlchemy | 1-hour stock data cache with expiry |
| Query logging | PostgreSQL | Every query logged with latency + confidence |
| Auth | JWT (python-jose) | Register, login, 24-hour token expiry |
| Rate limiting | slowapi + Redis | 20 req/min per IP |
| Background jobs | Celery + Redis broker | Scheduled index rebuild at 2 AM IST |
| Migrations | Alembic | Schema version history |
| Price data | yfinance async | Live NSE OHLCV data |
| Fundamental data | Screener.in scrape | ROCE, ROE, PE, book value |
| MCP server | FastMCP | 3 tools exposed for Claude tool-use |
| Backend | FastAPI async | REST + SSE endpoints |
| Frontend | HTML/JS | Chat UI + Chart.js price charts |
| Containers | Docker + Docker Compose | One-command local setup |
| Deployment | Hugging Face Spaces | Free live URL |

## Features

**AI Layer:**
- Streaming responses — tokens appear progressively via SSE
- Hybrid retrieval — BM25 keyword + semantic search combined
- Cross-encoder re-ranking — retrieved chunks re-scored for relevance
- Multi-turn memory — entity context carried across follow-up questions
- Confidence scoring — grounding score, coverage score, hallucination check
- MCP compatible — exposes tools for any Claude-powered client

**Backend Layer:**
- JWT authentication — register, login, protected endpoints
- Rate limiting — 20 requests/minute per IP backed by Redis
- PostgreSQL persistence — query logs, stock cache, user accounts
- Redis distributed cache — shared across workers, survives restarts
- Celery task queue — scheduled index rebuild, cache warming
- Alembic migrations — schema versioned and trackable
- Async parallel data fetching — all stocks fetched concurrently
- Analytics endpoint — query insights from PostgreSQL

**Frontend:**
- Price charts — 1M/3M/6M/1Y charts for 50 stocks via Chart.js
- Dark theme chat UI with streaming token rendering
- Quick query buttons and conversation history

## Local Setup

### Option 1 — Docker Compose (recommended)

```bash
git clone https://github.com/chinmay-t-sheth/stocksense-ai
cd stocksense-ai
cp .env.example .env
# Add your GROQ_API_KEY to .env
docker-compose up
```

Open `http://localhost:7860`

### Option 2 — Manual

```bash
git clone https://github.com/chinmay-t-sheth/stocksense-ai
cd stocksense-ai
python3.10 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Add GROQ_API_KEY, DATABASE_URL, REDIS_URL to .env
```

Start services:
```bash
brew services start postgresql@15
brew services start redis
```

Run migrations:
```bash
alembic upgrade head
```

Build ChromaDB index:
```bash
python3 -c "from rag import build_index; build_index()"
```

Start Celery worker:
```bash
celery -A tasks worker --loglevel=info
```

Start app:
```bash
python3 main.py
```

Open `http://localhost:7860`

## API Reference

### Auth
| Method | Endpoint | Description |
|---|---|---|
| POST | `/auth/register` | Register new user, returns JWT |
| POST | `/auth/login` | Login, returns JWT |
| GET | `/auth/me` | Get current user (requires JWT) |

### Query
| Method | Endpoint | Description |
|---|---|---|
| POST | `/query` | Non-streaming query with Redis cache |
| POST | `/query/stream` | SSE streaming query |

### Stocks
| Method | Endpoint | Description |
|---|---|---|
| GET | `/stocks` | List all 50 supported symbols |
| GET | `/stocks/{symbol}` | Live fundamentals (Postgres cached) |
| GET | `/stocks/{symbol}/history` | OHLCV price history |

### Admin
| Method | Endpoint | Description |
|---|---|---|
| POST | `/admin/rebuild-index` | Queue Celery index rebuild task |
| POST | `/admin/warm-cache` | Queue Celery cache warm task |
| GET | `/admin/task/{task_id}` | Check Celery task status |

### Observability
| Method | Endpoint | Description |
|---|---|---|
| GET | `/analytics` | Query insights from PostgreSQL |
| GET | `/cache/stats` | Redis cache hit rate and memory |
| DELETE | `/cache` | Clear Redis cache |
| GET | `/health` | Health check |

## MCP Tools

```python
get_stock_info(symbol: str)       # Live fundamentals
search_stocks(query: str)         # Semantic search over 200 chunks
list_supported_stocks()           # All 50 NSE symbols
```

## Database Schema

```sql
users (id, username, password_hash, is_active, created_at)
query_log (id, session_id, username, query, query_type, answer,
           confidence_score, confidence_label, latency_ms, created_at)
stock_cache (symbol, data, fetched_at, expires_at)
```

## Tests

```bash
pytest test_stocksense.py -v
# 14 passed
```

## File Structure

```
stocksense-ai/
├── main.py              # FastAPI — all endpoints, auth, rate limiting
├── agent.py             # LangGraph 4-node agent + multi-turn memory
├── rag.py               # Hybrid search + reranking pipeline
├── data.py              # Async parallel yfinance + Screener fusion
├── classifier.py        # Rule-based query router (4 categories)
├── evaluator.py         # Confidence + grounding + hallucination scorer
├── mcp_server.py        # MCP tool definitions (FastMCP)
├── streamer.py          # Groq SSE token streaming
├── hybrid_search.py     # BM25 + semantic hybrid retrieval
├── reranker.py          # Cross-encoder re-ranking
├── cache.py             # Redis TTL query cache
├── database.py          # SQLAlchemy models — User, QueryLog, StockCache
├── auth.py              # JWT auth — register, login, token verification
├── tasks.py             # Celery — scheduled jobs, cache warming
├── test_stocksense.py   # 14 pytest tests
├── docker-compose.yml   # postgres + redis + celery + app
├── Dockerfile           # Container definition
├── alembic.ini          # Migration config
├── migrations/          # Schema version history
├── frontend/
│   └── index.html       # Dark theme chat UI + Chart.js price charts
├── requirements.txt
├── .env.example
└── README.md
```

## Supported Stocks

50 NSE stocks across IT, Banking, Pharma, Auto, FMCG, and Energy sectors.

**IT:** TCS, INFY, WIPRO, HCLTECH, TECHM, MPHASIS, PERSISTENT, COFORGE

**Banking:** HDFCBANK, ICICIBANK, AXISBANK, SBIN, KOTAKBANK, INDUSINDBK, FEDERALBNK, BANDHANBNK, PNB

**Pharma:** SUNPHARMA, DRREDDY, CIPLA, DIVISLAB, APOLLOHOSP, MANKIND, LAURUSLABS

**Auto:** MARUTI, HEROMOTOCO, BAJAJ-AUTO, EICHERMOT, TVSMOTOR, ASHOKLEY

**FMCG:** HINDUNILVR, ITC, NESTLEIND, DABUR, MARICO, BRITANNIA, COLPAL, EMAMILTD

**Energy/Infra:** RELIANCE, ONGC, COALINDIA, BPCL, GAIL, NTPC, POWERGRID, ADANIPORTS

**Finance:** BAJFINANCE, BAJAJFINSV, LT, TITAN

## Environment Variables

```
GROQ_API_KEY=           # Required — get from console.groq.com
DATABASE_URL=           # PostgreSQL connection string
REDIS_URL=              # Redis connection string
SECRET_KEY=             # JWT signing secret (change in production)
PORT=7860               # Server port
```