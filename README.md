---
title: StockSense AI
emoji: 📈
colorFrom: blue
colorTo: green
sdk: docker
pinned: false
---

# StockSense AI

AI-powered stock research agent for NSE-listed Indian equities. Ask questions in natural language — get grounded answers with live market data, confidence scoring, and streaming responses.

## Live Demo

🚀 [https://huggingface.co/spaces/chinmay-t-sheth/stocksense-ai](https://huggingface.co/spaces/chinmay-t-sheth/stocksense-ai)

## Architecture

```
User Query
    │
    ▼
┌─────────────────────────────────────────────┐
│  Classifier (rule-based LLM routing)        │
│  single_stock / comparison / sector / trend │
└─────────────────┬───────────────────────────┘
                  │
    ┌─────────────▼─────────────┐
    │  Fetcher                  │
    │  yfinance + Screener.in   │
    │  async parallel fetch     │
    └─────────────┬─────────────┘
                  │
    ┌─────────────▼─────────────┐
    │  Retriever                │
    │  BM25 + Semantic hybrid   │
    │  Cross-encoder reranking  │
    └─────────────┬─────────────┘
                  │
    ┌─────────────▼─────────────┐
    │  Answerer                 │
    │  Groq — Llama 3.3 70B     │
    │  SSE streaming            │
    │  Multi-turn memory        │
    └─────────────┬─────────────┘
                  │
    ┌─────────────▼─────────────┐
    │  Evaluator                │
    │  Grounding + confidence   │
    │  Hallucination detection  │
    └───────────────────────────┘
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
| Cache | In-memory TTL cache | 5-min query cache, zero repeat API cost |
| Price data | yfinance async | Live NSE OHLCV data |
| Fundamental data | Screener.in scrape | ROCE, ROE, PE, book value |
| MCP server | FastMCP | 3 tools exposed for Claude tool-use |
| Backend | FastAPI async | REST + SSE endpoints |
| Frontend | HTML/JS | Chat UI + Chart.js price charts |
| Deployment | Hugging Face Spaces | Free live URL |

## Features

- **Streaming responses** — tokens appear progressively via SSE
- **Hybrid retrieval** — BM25 keyword + semantic search combined
- **Cross-encoder re-ranking** — retrieved chunks re-scored for relevance
- **Multi-turn memory** — entity context carried across follow-up questions
- **Confidence scoring** — grounding score, coverage score, hallucination check
- **Price charts** — 1M/3M/6M/1Y charts for 50 stocks via Chart.js
- **Query cache** — 5-minute TTL cache, repeat queries served instantly
- **Async parallel fetching** — all stock data fetched concurrently
- **MCP compatible** — exposes tools for any Claude-powered client

## Setup

```bash
git clone https://github.com/chinmay-t-sheth/stocksense-ai
cd stocksense-ai
python3.10 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

Create `.env`:
```
GROQ_API_KEY=your_groq_key_here
```

Build ChromaDB index (first time only):
```bash
python3 -c "from rag import build_index; build_index()"
```

Run:
```bash
python3 main.py
```

Open `http://localhost:8000`

## API Endpoints

| Method | Endpoint | Description |
|---|---|---|
| POST | `/query` | Non-streaming query with cache |
| POST | `/query/stream` | SSE streaming query |
| GET | `/stocks` | List all 50 supported symbols |
| GET | `/stocks/{symbol}` | Live fundamentals for a stock |
| GET | `/stocks/{symbol}/history` | OHLCV price history |
| POST | `/index` | Rebuild ChromaDB index |
| GET | `/cache/stats` | Cache hit rate and size |
| DELETE | `/cache` | Clear query cache |
| GET | `/health` | Health check |

## MCP Tools

```python
get_stock_info(symbol: str)       # Live fundamentals
search_stocks(query: str)         # Semantic search
list_supported_stocks()           # All 50 symbols
```

## Tests

```bash
pytest test_stocksense.py -v
# 14 passed
```

## File Structure

```
stocksense-ai/
├── main.py              # FastAPI async server + all endpoints
├── agent.py             # LangGraph 4-node agent + multi-turn memory
├── rag.py               # Hybrid search + reranking pipeline
├── data.py              # Async parallel yfinance + Screener fusion
├── classifier.py        # Rule-based query router (4 categories)
├── evaluator.py         # Confidence + grounding + hallucination scorer
├── mcp_server.py        # MCP tool definitions (FastMCP)
├── streamer.py          # Groq SSE token streaming
├── hybrid_search.py     # BM25 + semantic hybrid retrieval
├── reranker.py          # Cross-encoder re-ranking
├── cache.py             # In-memory TTL query cache
├── test_stocksense.py   # 14 pytest tests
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