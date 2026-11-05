---
title: StockSense AI
emoji: 📈
colorFrom: blue
colorTo: green
sdk: docker
pinned: false
---

# StockSense AI

AI-assisted research for 50 supported NSE-listed Indian equities. Ask questions in natural language, inspect company data and historical intraday rankings, or use the price charts. Answers include source and freshness context where available. It is a research tool, not a broker, execution system, or validated trading signal.

## Live Demo

🚀 [https://huggingface.co/spaces/chinmay-t-sheth/stocksense-ai](https://huggingface.co/spaces/chinmay-t-sheth/stocksense-ai)

> **Note:** The demo can run without PostgreSQL, Redis, or Celery. In that mode, query and rate-limit caches use process memory, database-backed authentication and logging are unavailable, and scheduled jobs do not run. Query answering still requires a configured Groq key and usable retrieval data.

## Architecture

```
Browser question + conversation history
    │
    ▼
┌─────────────────────────────────────────────────────────┐
│  FastAPI Backend (validation, rate limit, optional JWT) │
│  Rate limit: 20 req/min per IP (Redis or memory)        │
└─────────────────────────┬───────────────────────────────┘
                          │
           ┌──────────────▼──────────────┐
           │  Cache Layer                │
           │  Redis (production)         │
           │  In-memory fallback (demo)  │
           │  TTL: 5 minutes; full       │
           │  request history in key     │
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

1. **Browser** sends `POST /query/stream` with a question, up to 8 prior turns, and a session ID. The backend validates and trims the text, then applies the per-IP rate limit. An optional bearer token identifies a logged-in user; invalid tokens are rejected.
2. **`main.py`** checks the query cache. Its key includes the normalized question, the full supplied history, and a cache version. A hit returns the saved answer as an SSE token and completion event; when PostgreSQL is available, the request is logged.
3. On a miss, **`agent.py`** runs planner → fetcher → retriever, streams actual provider text deltas from Groq, evaluates the completed answer, and emits the final SSE event with confidence metadata and updated history. The streaming path calls these workflow functions directly; non-streaming `POST /query` runs the equivalent LangGraph graph through `run_query()` in a worker thread.
4. **Planner (`classifier.py`)** uses ordered keyword rules and stock aliases to label the query as `single_stock`, `comparison`, `sector`, `trend`, `ranking`, or `unknown`.
5. **Fetcher** uses the latest completed PostgreSQL ranking run for ranking questions, then attempts a quick live calculation if saved results are absent. For company questions it gets supported-stock data from `data.py`, which prefers a fresh PostgreSQL cache, then live yfinance/Screener.in providers, then a clearly marked stale snapshot.
6. **Retriever (`rag.py`)** searches indexed stock-data chunks. The normal path combines BM25 keyword scores and ChromaDB semantic scores, then reranks candidates with a cross-encoder. If native retrieval dependencies or services fail, or the native index is empty, it falls back to lexical search over bundled snapshot data. `/ready` reports this as `lexical-fallback`.
7. **Answerer** builds a prompt from retrieved text, fetched data, and recent conversation turns, then calls the configured Groq model. For ranking answers it includes the ranking data date and staleness status when supplied. `evaluator.py` calculates a heuristic grounding/coverage score; it is not a calibrated probability of correctness.
8. After a successful answer, **`main.py`** caches the result for five minutes and logs the request to PostgreSQL when available. The browser displays provider deltas, safely escapes rendered answer text, and updates conversation history from the completion event.
9. **Price charts** use a separate `GET /stocks/{symbol}/history` request and are not part of the AI query pipeline.

## Tech Stack

| Layer | Technology | Role |
|---|---|---|
| Agent orchestration | LangGraph | 4-node stateful graph with typed state |
| LLM | Groq — configurable with `GROQ_MODEL` | Answer generation; default `openai/gpt-oss-20b` |
| Streaming | SSE provider deltas | Real upstream streaming with terminal evaluation metadata |
| Embeddings | HuggingFace sentence-transformers | all-MiniLM-L6-v2, local model |
| Vector store | ChromaDB | Up to 200 stock-data chunks, cosine similarity |
| Keyword search | BM25 (rank-bm25) | Exact financial term matching |
| Re-ranking | CrossEncoder ms-marco-MiniLM-L-6-v2 | Retrieve-then-rerank pattern |
| Query cache | Redis + memory fallback | 5-min TTL; avoids repeat model calls for matching question/history |
| Stock cache | PostgreSQL JSON | 1-hour TTL, reduces provider calls |
| Query logging | PostgreSQL | Latency, confidence, type per query |
| Rankings | PostgreSQL stock_rankings | Two-pass intraday ranker results |
| Auth | JWT + bcrypt | Stateless 24-hour tokens; administrator claims protect mutation endpoints |
| Rate limiting | slowapi + Redis/memory | 20 req/min per IP |
| Background jobs | Celery + Redis broker | Scheduled daily ranking + index rebuild |
| Migrations | Alembic | Schema versioned like code |
| Price data | yfinance | OHLCV and company data; synchronous yfinance calls are offloaded to a worker thread |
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
- **Heuristic answer scoring** — phrase-based grounding (40%) + word overlap (60%) - phrase penalty; this is a signal, not a calibrated probability
- **MCP server** — 3 tools for any Claude-powered client

### Quantitative Ranking
- **Two-pass intraday ranker** — Pass 1: magnitude (snap-to-EOD % moves, 2%/3% thresholds) + Pass 2: trend persistence (R² regression + Heikin Ashi consistency)
- **Celery scheduled** — runs daily at 9:30 AM IST, stores in Postgres
- **Agent integrated** — "which stocks have momentum?" → reads from Postgres instantly
- **REST endpoint** — `GET /stocks/rank` returns one complete run with run ID, as-of date, and stale flag

### Backend Layer
- **FastAPI** — async endpoints; blocking model and chart-history calls are offloaded where needed
- **PostgreSQL** — query_log, stock_cache (1hr TTL), stock_rankings, users
- **Redis** — distributed query cache + rate limiting backend
- **Celery** — scheduled index rebuild (2 AM IST) + daily rank (9:30 AM IST)
- **JWT auth** — register/login/protected admin operations (frontend query requests are anonymous)
- **Rate limiting** — 20 req/min per IP, Redis backend, memory fallback
- **Alembic migrations** — schema versioned and trackable
- **Graceful degradation** — works without Postgres/Redis (HuggingFace demo mode)

### Data Layer
- **Two sources** — yfinance data plus Screener.in ratios when the site is reachable
- **Parallel fetch** — multiple symbols are gathered concurrently with `asyncio.gather`; yfinance calls run in worker threads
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
| Query caching | ⚠️ Process memory only | ✅ Redis |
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
| POST | `/query/stream` | SSE; streams provider deltas on a miss and emits the cached answer on a hit |

### Stocks
| Method | Endpoint | Description |
|---|---|---|
| GET | `/stocks` | All 50 supported NSE symbols |
| GET | `/stocks/rank` | Latest completed intraday ranking run from Postgres, including as-of/stale metadata |
| GET | `/stocks/{symbol}` | Live fundamentals, Postgres cached 1hr |
| GET | `/stocks/{symbol}/history?period=3mo` | OHLCV for Chart.js |
| POST | `/index` | Admin JWT required; start an index build as a FastAPI background task |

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
| GET | `/health` | Liveness-style status, version, configured stock count, database status |
| GET | `/live` | Lightweight container liveness check |
| GET | `/ready` | Groq configuration, optional services, and retrieval backend status |

## MCP Tools

```python
get_stock_info(symbol: str)    # Live fundamentals for any supported stock
search_stocks(query: str)      # Hybrid keyword + semantic retrieval over indexed chunks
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

CREATE TABLE ranking_runs (
    run_id VARCHAR(36) PRIMARY KEY,
    run_date DATE NOT NULL,
    as_of_date DATE,
    status VARCHAR(20) NOT NULL,
    algorithm_version VARCHAR(20) NOT NULL,
    universe_size INTEGER,
    result_count INTEGER,
    failure_count INTEGER,
    started_at TIMESTAMP NOT NULL,
    completed_at TIMESTAMP
);

CREATE TABLE stock_rankings (
    id SERIAL PRIMARY KEY,
    run_id VARCHAR(36) NOT NULL REFERENCES ranking_runs(run_id),
    symbol VARCHAR(20),
    rank INTEGER,
    combined_score FLOAT,
    mag_norm FLOAT,
    trend_norm FLOAT,
    mag_score FLOAT,
    mag_bias VARCHAR(20),
    mag_p_abs2 FLOAT,
    mag_p_abs3 FLOAT,
    mag_mean_abs FLOAT,
    trend_score FLOAT,
    trend_direction VARCHAR(10),
    avg_r2 FLOAT,
    avg_ha_score FLOAT,
    total_days INTEGER,
    up_days INTEGER,
    down_days INTEGER,
    run_date DATE NOT NULL,
    ranked_at TIMESTAMP DEFAULT NOW(),
    UNIQUE (run_id, symbol)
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
| `run_daily_rank_task` | 9:30 AM IST | Two-pass rank of the 208-symbol universe, stores one complete ranking run with an as-of date |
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
