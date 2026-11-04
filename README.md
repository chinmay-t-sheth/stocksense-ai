---
title: StockSense AI
emoji: 📈
colorFrom: blue
colorTo: green
sdk: docker
pinned: false
---

# StockSense AI

AI-assisted stock research service for NSE-listed Indian equities. Ask questions in natural language and receive source-aware answers, historical intraday rankings, and streaming responses. It is a research tool, not a broker, execution system, or validated trading signal.

## Live Demo

🚀 [https://huggingface.co/spaces/chinmay-t-sheth/stocksense-ai](https://huggingface.co/spaces/chinmay-t-sheth/stocksense-ai)

> **Note:** Demo runs without PostgreSQL/Redis/Celery. Core AI features work. Auth, query logging, and scheduled ranking unavailable in demo.

## Architecture

```
User Query
    │
    ▼
┌─────────────────────────────────────────────────────────┐
│  FastAPI Backend (async, rate limited, optional JWT)    │
│  Rate limit: 20 req/min per IP (Redis or memory)        │
└─────────────────────────┬───────────────────────────────┘
                          │
           ┌──────────────▼──────────────┐
           │  Cache Layer                │
           │  Redis (production)         │
           │  In-memory fallback (demo)  │
           │  TTL: 5 minutes             │
           └──────────────┬──────────────┘
                          │ cache miss
                          ▼
┌─────────────────────────────────────────────────────────┐
│                  LangGraph Agent                        │
│                                                         │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌────────┐  │
│  │ Planner  │→ │ Fetcher  │→ │Retriever │→ │Answerer│  │
│  │          │  │          │  │          │  │        │  │
│  │Classify  │  │yfinance  │  │BM25 +    │  │Groq    │  │
│  │query     │  │Screener  │  │Semantic  │  │Groq    │  │
│  │type +    │  │Postgres  │  │Hybrid    │  │3.3 70B │  │
│  │entities  │  │cache     │  │+Reranking│  │        │  │
│  │          │  │or ranking│  │          │  │        │  │
│  └──────────┘  └──────────┘  └──────────┘  └────────┘  │
│                                                         │
│  Typed state flows through all nodes                    │
│  Multi-turn memory via conversation history             │
└─────────────────────────┬───────────────────────────────┘
                          │
           ┌──────────────▼──────────────┐
           │  Evaluator                  │
           │  Grounding score (40%)      │
           │  Coverage score (60%)       │
           │  Hallucination penalty      │
           └──────────────┬──────────────┘
                          │
           ┌──────────────▼──────────────┐
           │  PostgreSQL (if available)  │
           │  Log query + confidence     │
           │  + latency + username       │
           └─────────────────────────────┘
```

## How a Query Flows Through the System

1. **Browser** sends `POST /query/stream` with query and history
2. **main.py** checks rate limit → checks Redis cache → calls `run_query()` in thread pool
3. **agent.py Node 1 (Planner)** → `classifier.py` → returns `query_type` and `entities`
4. **agent.py Node 2 (Fetcher)**:
   - If `ranking` → `ranker.py` reads the latest complete run from PostgreSQL and reports its age
   - If stock query → `data.py` checks Postgres `stock_cache` → yfinance + Screener.in
5. **agent.py Node 3 (Retriever)** → `rag.py` → `hybrid_search.py` (BM25 + semantic) → `reranker.py` (cross-encoder) → top 5 chunks
6. **agent.py Node 4 (Answerer)** → builds context from chunks + fetched data + history → configured Groq model → `evaluator.py` scores it
7. **main.py** forwards actual Groq deltas through SSE; cache/log writes happen after the terminal event
8. **main.py** logs to Postgres `query_log` → stores in Redis cache
9. **Browser** renders tokens progressively → shows confidence badge → stores history

## Tech Stack

| Layer | Technology | Role |
|---|---|---|
| Agent orchestration | LangGraph | 4-node stateful graph with typed state |
| LLM | Groq — configurable with `GROQ_MODEL` | Answer generation; default `openai/gpt-oss-20b` |
| Streaming | SSE provider deltas | Real upstream streaming with terminal evaluation metadata |
| Embeddings | HuggingFace sentence-transformers | all-MiniLM-L6-v2, local, free |
| Vector store | ChromaDB | 200 chunks, cosine similarity |
| Keyword search | BM25 (rank-bm25) | Exact financial term matching |
| Re-ranking | CrossEncoder ms-marco-MiniLM-L-6-v2 | Retrieve-then-rerank pattern |
| Query cache | Redis + memory fallback | 5-min TTL, zero repeat API cost |
| Stock cache | PostgreSQL JSON | 1-hour TTL, reduces provider calls |
| Query logging | PostgreSQL | Latency, confidence, type per query |
| Rankings | PostgreSQL stock_rankings | Two-pass intraday ranker results |
| Auth | JWT + bcrypt | Stateless 24-hour tokens; administrator claims protect mutation endpoints |
| Rate limiting | slowapi + Redis/memory | 20 req/min per IP |
| Background jobs | Celery + Redis broker | Scheduled daily ranking + index rebuild |
| Migrations | Alembic | Schema versioned like code |
| Price data | yfinance async | Live NSE OHLCV data |
| Fundamental data | Screener.in scrape | ROCE, ROE, PE, book value |
| Intraday ranking | Two-pass ranker | Magnitude (snap-to-EOD) + Trend (R² + HA) |
| MCP server | FastMCP | 3 tools for Claude tool-use protocol |
| Backend | FastAPI async | ASGI, thread pool for blocking calls |
| Frontend | HTML/JS + Chart.js | Dark theme chat + price charts |
| Containers | Docker + Docker Compose | One-command full stack |
| Deployment | Hugging Face Spaces | Free, graceful degradation |

## Features

### AI Layer
- **LangGraph 4-node agent** — Planner → Fetcher → Retriever → Answerer with typed AgentState
- **5 query types** — single_stock, comparison, sector, trend, ranking
- **Hybrid retrieval** — BM25 keyword + ChromaDB semantic, 50/50 blend
- **Cross-encoder re-ranking** — retrieve 10 candidates, rerank to top 5
- **Multi-turn memory** — entity injection from history for follow-up questions
- **Confidence scoring** — grounding (40%) + coverage (60%) - hallucination penalty
- **MCP server** — 3 tools for any Claude-powered client

### Quantitative Ranking
- **Two-pass intraday ranker** — Pass 1: magnitude (snap-to-EOD % moves, 2%/3% thresholds) + Pass 2: trend persistence (R² regression + Heikin Ashi consistency)
- **Celery scheduled** — runs daily at 9:30 AM IST, stores in Postgres
- **Agent integrated** — "which stocks have momentum?" → reads from Postgres instantly
- **REST endpoint** — `GET /stocks/rank` returns one complete run with run ID, as-of date, and stale flag

### Backend Layer
- **Async FastAPI** — all endpoints async, blocking calls in `asyncio.to_thread`
- **PostgreSQL** — query_log, stock_cache (1hr TTL), stock_rankings, users
- **Redis** — distributed query cache + rate limiting backend
- **Celery** — scheduled index rebuild (2 AM IST) + daily rank (9:30 AM IST)
- **JWT auth** — register/login/protected endpoints (backend complete, frontend uses anonymous)
- **Rate limiting** — 20 req/min per IP, Redis backend, memory fallback
- **Alembic migrations** — schema versioned and trackable
- **Graceful degradation** — works without Postgres/Redis (HuggingFace demo mode)

### Data Layer
- **Two sources** — yfinance (raw financials) + Screener.in (Indian market ratios)
- **Async parallel fetch** — all stocks fetched concurrently via `asyncio.gather`
- **Source-aware fallback** — fresh PostgreSQL cache → live providers → explicitly stale JSON snapshot
- **50 NSE stocks** — IT, Banking, Pharma, Auto, FMCG, Energy, Finance

### Frontend
- **Price charts** — 1M/3M/6M/1Y OHLCV via Chart.js, auto-switches on stock query
- **Dark theme chat** — provider-delta rendering, confidence badges, query type labels
- **Conversation history** — maintained in JS, sent with every request for multi-turn

## Quick Start

### Option 1 — Docker Compose (Full Stack, Recommended)

```bash
git clone https://github.com/chinmay-t-sheth/stocksense-ai
cd stocksense-ai
cp .env.example .env
# Add GROQ_API_KEY to .env
docker compose up
```

Open `http://localhost:7860`

### Option 2 — Manual (Development)

```bash
git clone https://github.com/chinmay-t-sheth/stocksense-ai
cd stocksense-ai
python3.10 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Add GROQ_API_KEY, DATABASE_URL, REDIS_URL to .env

# Start services
brew services start postgresql@15
brew services start redis

# Run migrations
alembic upgrade head

# Build ChromaDB index (first time only, ~4 minutes)
python3 -c "from rag import build_index; build_index()"

# Terminal 1: Celery worker
celery -A tasks worker --loglevel=info

# Terminal 2: App
python3 main.py
```

Open `http://localhost:7860`

### Option 3 — Minimal (Demo Only)

```bash
git clone https://github.com/chinmay-t-sheth/stocksense-ai
cd stocksense-ai
python3.10 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
echo "GROQ_API_KEY=your_key" > .env
python3 -c "from rag import build_index; build_index()"
python3 main.py
```

Works without PostgreSQL/Redis. Core AI features fully functional.

## Feature Availability

| Feature | Minimal | Full Stack |
|---------|---------|------------|
| AI stock research | ✅ | ✅ |
| Price charts | ✅ | ✅ |
| Query caching | ⚠️ Memory only | ✅ Redis |
| Query logging | ❌ | ✅ PostgreSQL |
| Stock data cache | ❌ | ✅ PostgreSQL 1hr TTL |
| JWT auth | ❌ | ✅ |
| Analytics endpoint | ❌ | ✅ |
| Scheduled ranking | ❌ | ✅ Celery |
| Rate limiting | ⚠️ Memory only | ✅ Redis |

## API Reference

### Auth
| Method | Endpoint | Description |
|---|---|---|
| POST | `/auth/register` | Register user, returns JWT |
| POST | `/auth/login` | Login, returns JWT |
| GET | `/auth/me` | Verify token, returns username |

### Query
| Method | Endpoint | Description |
|---|---|---|
| POST | `/query` | Non-streaming, Redis cached, logged to Postgres |
| POST | `/query/stream` | Real provider-delta SSE, cached and logged after completion |

### Stocks
| Method | Endpoint | Description |
|---|---|---|
| GET | `/stocks` | All 50 supported NSE symbols |
| GET | `/stocks/rank` | Today's intraday rankings from Postgres |
| GET | `/stocks/{symbol}` | Live fundamentals, Postgres cached 1hr |
| GET | `/stocks/{symbol}/history?period=3mo` | OHLCV for Chart.js |

### Admin
| Method | Endpoint | Description |
|---|---|---|
| POST | `/admin/rebuild-index` | Admin JWT required; queue ChromaDB rebuild |
| POST | `/admin/warm-cache` | Admin JWT required; queue stock cache warm |
| POST | `/admin/run-ranker` | Admin JWT required; queue intraday ranking |
| GET | `/admin/task/{task_id}` | Admin JWT required; check task status |

### Observability
| Method | Endpoint | Description |
|---|---|---|
| GET | `/analytics` | Query insights from Postgres |
| GET | `/cache/stats` | Cache hits, misses, backend type |
| DELETE | `/cache` | Clear Redis/memory cache |
| GET | `/health` | Status, version, stock count |

## MCP Tools

```python
get_stock_info(symbol: str)    # Live fundamentals for any supported stock
search_stocks(query: str)      # Hybrid semantic search over 200 chunks
list_supported_stocks()        # All 50 NSE symbols
```

Connect to Claude Desktop:
```json
{
  "mcpServers": {
    "stocksense": {
      "command": "python3",
      "args": ["mcp_server.py"],
      "cwd": "/path/to/stocksense-ai"
    }
  }
}
```

## Database Schema

```sql
CREATE TABLE users (
    id SERIAL PRIMARY KEY,
    username VARCHAR(50) UNIQUE,
    password_hash VARCHAR(256),
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE query_log (
    id SERIAL PRIMARY KEY,
    session_id VARCHAR(64),
    username VARCHAR(50),
    query TEXT,
    query_type VARCHAR(20),
    answer TEXT,
    confidence_score FLOAT,
    confidence_label VARCHAR(10),
    latency_ms INTEGER,
    created_at TIMESTAMP DEFAULT NOW()
);

CREATE TABLE stock_cache (
    symbol VARCHAR(20) PRIMARY KEY,
    data JSON,
    fetched_at TIMESTAMP,
    expires_at TIMESTAMP
);

CREATE TABLE stock_rankings (
    id SERIAL PRIMARY KEY,
    symbol VARCHAR(20),
    rank INTEGER,
    combined_score FLOAT,
    mag_norm FLOAT,
    trend_norm FLOAT,
    mag_score FLOAT,
    mag_bias VARCHAR(20),
    mag_p_abs2 FLOAT,
    trend_score FLOAT,
    trend_direction VARCHAR(10),
    avg_r2 FLOAT,
    avg_ha_score FLOAT,
    total_days INTEGER,
    run_date VARCHAR(10),
    ranked_at TIMESTAMP DEFAULT NOW()
);
```

## Two-Pass Intraday Ranker

```
Pass 1 — MAGNITUDE
For each stock, for each trading day (59 days lookback):
  snap_price = first 5-min bar at or after 9:20 AM IST
  eod_price  = last 5-min bar at or before 3:15 PM IST
  move%      = (eod - snap) / snap × 100

Stats computed:
  pAbs2 = % of days where |move| > 2%
  pAbs3 = % of days where |move| > 3%
  meanAbs = average |move|

Magnitude score = 50% pAbs2 + 30% pAbs3 + 20% meanAbs (percentile ranked)

Pass 2 — TREND PERSISTENCE
For each trading day:
  R² = fit quality of linear regression on normalized close prices
  Heikin Ashi consistency = max consecutive same-color candles / total bars

Trend score = 50% R²_consistency + 50% HA_consistency (percentile ranked)

Combined = 50% MagNorm + 50% TrendNorm (both normalized 0-100)
```

## Celery Scheduled Jobs

| Job | Schedule | What It Does |
|-----|----------|-------------|
| `rebuild_index_task` | 2:00 AM IST | Re-fetches 50 stocks, re-embeds 200 chunks |
| `run_daily_rank_task` | 9:30 AM IST | Two-pass rank of the 208-symbol universe, stores one atomic ranking run |
| `warm_stock_cache_task` | Manual trigger | Pre-fetches all 50 stocks into Postgres cache |

## Tests

```bash
pytest -q
```

The suite covers classification, alias canonicalization, cache isolation and expiry, authentication, authorization, API status contracts, true streaming, data provenance and fallback, migrations/models, ranking math and run selection, scheduling, Docker exclusions, and frontend injection prevention.

## File Structure

```
stocksense-ai/
├── main.py                  # FastAPI — all endpoints, rate limiting, SSE streaming
├── agent.py                 # LangGraph 4-node agent + multi-turn memory
├── rag.py                   # ChromaDB index builder + 3-layer retrieve()
├── data.py                  # Async parallel yfinance + Screener.in + Postgres cache
├── classifier.py            # Rule-based router — 5 query types
├── evaluator.py             # Confidence: grounding + coverage + hallucination
├── ranker.py                # Two-pass intraday ranker + Postgres read/write
├── mcp_server.py            # FastMCP — 3 tools for Claude
├── streamer.py              # Standalone Groq streaming helper
├── hybrid_search.py         # BM25 + semantic fusion, alpha=0.5
├── reranker.py              # Cross-encoder re-ranking, lazy loaded
├── cache.py                 # Redis TTL cache + in-memory fallback
├── database.py              # SQLAlchemy models + graceful degradation
├── auth.py                  # JWT — hash, verify, create, decode
├── tasks.py                 # Celery tasks + beat schedule
├── test_stocksense.py       # Original focused unit tests
├── tests/                   # Reliability, API, security, data, and ranker tests
├── manage.py                # Explicit administrator bootstrap command
├── stock_data_snapshot.json # Pre-built stock data for cloud deployment
├── docker-compose.yml       # postgres + redis + migration + worker + beat + app
├── Dockerfile               # python:3.10-slim, layer-cached
├── alembic.ini              # Migration config
├── migrations/              # Schema version history
│   └── versions/
├── frontend/
│   └── index.html           # Dark theme chat + Chart.js price charts
├── requirements.txt
├── .env.example
└── README.md
```

## Design Decisions

| Decision | Choice | Reason |
|----------|--------|--------|
| LLM routing | Rule-based over Ollama/TinyLlama | Evaluated both — rule-based is deterministic, instant, sufficient for 5 fixed categories |
| Embeddings | Local HuggingFace | No API cost, no latency, no external dependency |
| Retrieval | Hybrid BM25 + semantic | Financial terms need exact matching; concepts need semantic |
| Re-ranking | Cross-encoder | Higher accuracy; retrieve-then-rerank is production standard |
| Streaming | Provider-delta SSE | Reduces time to first token and supports client disconnect detection |
| Cache backend | Redis + memory fallback | Distributed in production, degrades to in-memory for demo |
| Intraday data | Two-pass quantitative | Combines magnitude (how much it moves) with trend quality (how cleanly it trends) |
| Auth | JWT for users, admin claims for mutations | Anonymous research remains available; admin/cache/index operations are protected |
| Degradation | Graceful on all services | Same codebase runs locally with full stack and on HF Spaces without any services |

## Environment Variables

```bash
# Required
GROQ_API_KEY=           # Get free from console.groq.com
GROQ_MODEL=openai/gpt-oss-20b

# Required for full backend (optional for demo)
DATABASE_URL=postgresql://stocksense:stocksense@localhost:5432/stocksense
REDIS_URL=redis://localhost:6379/0
SECRET_KEY=             # JWT signing secret — change in production

# Optional
PORT=7860               # Server port (default 7860)
RUN_STARTUP_RANKER=false # Keep false; use Celery Beat or protected manual trigger
```

Create or rotate an administrator explicitly after migrations:

```bash
python manage.py create-admin your_username
```

Market records include `source`, `fetched_at`, and `stale`. If live providers fail, bundled snapshot values are returned only as a visibly stale fallback. Ranking results include a run ID and as-of date; a stale historical run is never presented as a fresh run.

## Supported Stocks — 50 NSE Symbols

**IT (8):** TCS, INFY, WIPRO, HCLTECH, TECHM, MPHASIS, PERSISTENT, COFORGE

**Banking (9):** HDFCBANK, ICICIBANK, AXISBANK, SBIN, KOTAKBANK, INDUSINDBK, FEDERALBNK, BANDHANBNK, PNB

**Pharma (7):** SUNPHARMA, DRREDDY, CIPLA, DIVISLAB, APOLLOHOSP, MANKIND, LAURUSLABS

**Auto (6):** MARUTI, HEROMOTOCO, BAJAJ-AUTO, EICHERMOT, TVSMOTOR, ASHOKLEY

**FMCG (8):** HINDUNILVR, ITC, NESTLEIND, DABUR, MARICO, BRITANNIA, COLPAL, EMAMILTD

**Energy/Infra (8):** RELIANCE, ONGC, COALINDIA, BPCL, GAIL, NTPC, POWERGRID, ADANIPORTS

**Finance (4):** BAJFINANCE, BAJAJFINSV, LT, TITAN
