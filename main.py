import os
import asyncio
import logging
import json
from fastapi import FastAPI, BackgroundTasks
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from sse_starlette.sse import EventSourceResponse
from pydantic import BaseModel
from agent import run_query
from rag import build_index, retrieve
from data import STOCKS, fetch_multiple_async
from classifier import classify_query
from evaluator import score_confidence
from streamer import stream_answer
from dotenv import load_dotenv
from cache import cache
import yfinance as yf
import pandas as pd

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s — %(message)s"
)
logger = logging.getLogger("stocksense")

if not os.getenv("GROQ_API_KEY"):
    raise RuntimeError("GROQ_API_KEY missing from .env")

app = FastAPI(title="StockSense AI", version="2.0.0")
app.mount("/static", StaticFiles(directory="frontend"), name="static")

class QueryRequest(BaseModel):
    query: str
    history: list = []

class IndexRequest(BaseModel):
    symbols: list = STOCKS

@app.get("/")
async def root():
    return FileResponse("frontend/index.html")

@app.post("/query")
async def query_endpoint(req: QueryRequest):
    logger.info(f"Query received: {req.query}")

    # Check cache first
    cached = cache.get(req.query, req.history)
    if cached:
        logger.info(f"Cache hit for: {req.query}")
        return cached

    try:
        result = await asyncio.to_thread(run_query, req.query, req.history)
        logger.info(f"Query answered: confidence={result['evaluation']['confidence_label']}")
        response = {
            "answer": result["answer"],
            "query_type": result["query_type"],
            "confidence": result["evaluation"],
            "history": result["history"]
        }
        cache.set(req.query, req.history, response)
        return response
    except Exception as e:
        logger.error(f"Query failed: {e}")
        return {
            "answer": "Something went wrong. Please try again.",
            "query_type": "unknown",
            "confidence": {"confidence_label": "low", "confidence_score": 0},
            "history": req.history
        }
    
@app.get("/cache/stats")
async def cache_stats():
    return cache.stats()

@app.delete("/cache")
async def clear_cache():
    cache.clear()
    logger.info("Cache cleared")
    return {"status": "cleared"}

@app.post("/query/stream")
async def query_stream(req: QueryRequest):
    logger.info(f"Stream query: {req.query}")

    classification = await asyncio.to_thread(classify_query, req.query)
    chunks = await asyncio.to_thread(retrieve, req.query, 5)

    context_parts = ["=== Retrieved Context ==="] + chunks
    context = "\n".join(context_parts)
    prompt = f"Context:\n{context}\n\nQuestion: {req.query}"

    async def event_generator():
        full_answer = ""
        try:
            for token in stream_answer(prompt, req.history):
                full_answer += token.replace('\\n', '\n')
                yield {
                    "event": "token",
                    "data": json.dumps({"t": token})
                }

            evaluation = score_confidence(full_answer, chunks)
            yield {
                "event": "done",
                "data": json.dumps({
                    "query_type": classification["query_type"],
                    "confidence": evaluation,
                    "history": req.history + [{
                        "query": req.query,
                        "answer": full_answer
                    }]
                })
            }
        except Exception as e:
            logger.error(f"Stream error: {e}")
            yield {"event": "error", "data": str(e)}

    return EventSourceResponse(event_generator())

@app.post("/index")
async def index_endpoint(req: IndexRequest, background_tasks: BackgroundTasks):
    logger.info(f"Indexing {len(req.symbols)} stocks")
    background_tasks.add_task(build_index, req.symbols)
    return {"status": "indexing started", "symbols": req.symbols}

@app.get("/stocks")
async def list_stocks():
    return {"stocks": STOCKS}

@app.get("/stocks/{symbol}")
async def get_stock(symbol: str):
    symbol = symbol.upper()
    if symbol not in STOCKS:
        return {"error": f"{symbol} not supported"}
    logger.info(f"Fetching live data for {symbol}")
    results = await fetch_multiple_async([symbol])
    return results[symbol]

@app.get("/health")
async def health():
    return {"status": "ok", "stocks_indexed": len(STOCKS), "version": "2.0.0"}

@app.get("/stocks/{symbol}/history")
async def get_stock_history(symbol: str, period: str = "3mo"):
    """
    Returns OHLCV price history for charting.
    period: 1mo, 3mo, 6mo, 1y
    """
    symbol = symbol.upper()
    if symbol not in STOCKS:
        return {"error": f"{symbol} not supported"}

    valid_periods = ["1mo", "3mo", "6mo", "1y"]
    if period not in valid_periods:
        period = "3mo"

    try:
        ticker = yf.Ticker(f"{symbol}.NS")
        hist = ticker.history(period=period)
        if hist.empty:
            return {"error": "No data available"}

        return {
            "symbol": symbol,
            "period": period,
            "dates": hist.index.strftime("%Y-%m-%d").tolist(),
            "close": [round(float(x), 2) for x in hist["Close"].tolist()],
            "open": [round(float(x), 2) for x in hist["Open"].tolist()],
            "high": [round(float(x), 2) for x in hist["High"].tolist()],
            "low": [round(float(x), 2) for x in hist["Low"].tolist()],
            "volume": [int(x) for x in hist["Volume"].tolist()],
        }
    except Exception as e:
        logger.error(f"History fetch failed for {symbol}: {e}")
        return {"error": str(e)}
    
@app.on_event("startup")
async def startup_event():
    import os
    if not os.path.exists("./chroma_db") or not os.listdir("./chroma_db"):
        logger.info("Building index on startup...")
        await asyncio.to_thread(build_index, STOCKS)
        logger.info("Index built.")
    else:
        logger.info("Index found — skipping rebuild.")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 7860)), reload=False)