import os
import asyncio
import logging
import json
from fastapi import FastAPI, BackgroundTasks, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from sse_starlette.sse import EventSourceResponse
from pydantic import BaseModel, Field
from agent import run_query
from rag import build_index, retrieve
from data import STOCKS, fetch_multiple_async
from classifier import classify_query
from evaluator import score_confidence
from streamer import stream_answer
from dotenv import load_dotenv
from cache import cache
import yfinance as yf
from database import get_db, QueryLog, StockCache, create_tables, User
from sqlalchemy.orm import Session
from fastapi import Depends
import time
from datetime import datetime, timedelta
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from fastapi import Request
from auth import (
    hash_password, verify_password,
    create_access_token, get_current_user, require_auth
)

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s — %(message)s"
)
logger = logging.getLogger("stocksense")

if not os.getenv("GROQ_API_KEY"):
    raise RuntimeError("GROQ_API_KEY missing from .env")

app = FastAPI(title="StockSense AI", version="2.0.0")

try:
    create_tables()
    logger.info("Database connected.")
except Exception as e:
    logger.warning(f"Database unavailable — running without persistence: {e}")

try:
    import redis as _redis_test
    _r = _redis_test.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"))
    _r.ping()
    limiter = Limiter(
        key_func=get_remote_address,
        storage_uri=os.getenv("REDIS_URL", "redis://localhost:6379/0")
    )
    logger.info("Rate limiter using Redis backend")
except Exception:
    limiter = Limiter(
        key_func=get_remote_address,
        storage_uri="memory://"
    )
    logger.info("Rate limiter using memory backend")

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.mount("/static", StaticFiles(directory="frontend"), name="static")

class QueryRequest(BaseModel):
    query: str
    history: list = []

class IndexRequest(BaseModel):
    symbols: list = STOCKS

class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=6)

class LoginRequest(BaseModel):
    username: str
    password: str

@app.get("/")
async def root():
    return FileResponse("frontend/index.html")

@app.post("/query")
@limiter.limit("20/minute")
async def query_endpoint(request: Request, req: QueryRequest, db: Session = Depends(get_db)):
    logger.info(f"Query received: {req.query}")
    start_time = time.time()

    cached = cache.get(req.query, req.history)
    if cached:
        logger.info(f"Cache hit for: {req.query}")
        return cached

    try:
        result = await asyncio.to_thread(run_query, req.query, req.history)
        latency_ms = int((time.time() - start_time) * 1000)
        logger.info(f"Query answered: confidence={result['evaluation']['confidence_label']} latency={latency_ms}ms")

        if db:
            try:
                log_entry = QueryLog(
                    session_id=req.query[:64],
                    username=None,
                    query=req.query,
                    query_type=result["query_type"],
                    answer=result["answer"],
                    confidence_score=result["evaluation"]["confidence_score"],
                    confidence_label=result["evaluation"]["confidence_label"],
                    latency_ms=latency_ms
                )
                db.add(log_entry)
                db.commit()
            except Exception as e:
                logger.warning(f"Query log failed: {e}")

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
@limiter.limit("20/minute")
async def query_stream(request: Request, req: QueryRequest):
    logger.info(f"Stream query: {req.query}")

    # Run the full agent pipeline (planner → fetcher → retriever → answerer)
    result = await asyncio.to_thread(run_query, req.query, req.history)
    answer = result["answer"]

    async def event_generator():
        # Stream the pre-computed answer token by token
        full_text = ""
        try:
            for token in answer.replace('\\n', '\n'):
                full_text += token
                yield {
                    "event": "token",
                    "data": json.dumps({"t": token})
                }

            evaluation = result["evaluation"]
            yield {
                "event": "done",
                "data": json.dumps({
                    "query_type": result["query_type"],
                    "confidence": evaluation,
                    "history": result["history"]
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

@app.get("/stocks/rank")
async def get_stock_rankings(top: int = 20, db: Session = Depends(get_db)):
    if not db:
        return {"error": "Rankings unavailable in demo deployment", "rankings": []}
    try:
        from ranker import get_rankings_from_db
        rankings = get_rankings_from_db(db, top_n=top)
        if not rankings:
            return {
                "message": "No rankings available yet. Trigger /admin/run-ranker to generate.",
                "rankings": []
            }
        return {"rankings": rankings, "count": len(rankings)}
    except Exception as e:
        return {"error": str(e), "rankings": []}
    
@app.get("/stocks/{symbol}")
async def get_stock(symbol: str, db: Session = Depends(get_db)):
    symbol = symbol.upper()
    if symbol not in STOCKS:
        return {"error": f"{symbol} not supported"}

    if db:
        try:
            cached = db.query(StockCache).filter(
                StockCache.symbol == symbol,
                StockCache.expires_at > datetime.now()
            ).first()
            if cached:
                logger.info(f"[stocks] cache hit for {symbol}")
                return cached.data
        except Exception:
            pass

    logger.info(f"[stocks] fetching live data for {symbol}")
    results = await fetch_multiple_async([symbol])
    data = results[symbol]

    if db:
        try:
            existing = db.query(StockCache).filter(StockCache.symbol == symbol).first()
            if existing:
                existing.data = data
                existing.fetched_at = datetime.now()
                existing.expires_at = datetime.now() + timedelta(hours=1)
            else:
                db.add(StockCache(
                    symbol=symbol,
                    data=data,
                    fetched_at=datetime.now(),
                    expires_at=datetime.now() + timedelta(hours=1)
                ))
            db.commit()
        except Exception as e:
            logger.warning(f"Stock cache write failed: {e}")

    return data

@app.get("/health")
async def health():
    return {"status": "ok", "stocks_indexed": len(STOCKS), "version": "2.0.0"}

@app.get("/stocks/{symbol}/history")
async def get_stock_history(symbol: str, period: str = "3mo"):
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
    if not os.path.exists("./chroma_db") or not os.listdir("./chroma_db"):
        logger.info("Building index on startup...")
        await asyncio.to_thread(build_index, STOCKS)
        logger.info("Index built.")
    else:
        logger.info("Index found — skipping rebuild.")

    # Check if today's rankings exist; if not, run quick ranker in background
    try:
        from database import SessionLocal, StockRanking, DB_AVAILABLE
        from datetime import date
        if DB_AVAILABLE:
            db = SessionLocal()
            today = str(date.today())
            count = db.query(StockRanking).filter(
                StockRanking.run_date == today
            ).count()
            db.close()
            if count == 0:
                logger.info("No rankings for today — starting background quick-rank...")
                asyncio.get_event_loop().run_in_executor(None, _run_startup_ranker)
            else:
                logger.info(f"Found {count} rankings for today — skipping startup rank.")
    except Exception as e:
        logger.warning(f"Startup ranking check failed: {e}")


def _run_startup_ranker():
    """Run a quick rank on startup and store results in Postgres."""
    try:
        from ranker import get_top_stocks, QUICK_RANK_SYMBOLS, run
        from database import SessionLocal, StockRanking, DB_AVAILABLE
        from datetime import date

        if not DB_AVAILABLE:
            return

        logger.info(f"[startup-ranker] Ranking {len(QUICK_RANK_SYMBOLS)} stocks...")
        df = run(QUICK_RANK_SYMBOLS)
        if df is None or df.empty:
            logger.warning("[startup-ranker] No results")
            return

        today = str(date.today())
        db = SessionLocal()

        # Clear any partial data for today
        db.query(StockRanking).filter(StockRanking.run_date == today).delete()

        for _, row in df.iterrows():
            entry = StockRanking(
                symbol=str(row.get('symbol', '')),
                rank=int(row.get('Rank', 0)),
                combined_score=float(row.get('combined_score', 0)),
                mag_norm=float(row.get('mag_norm', 0)),
                trend_norm=float(row.get('trend_norm', 0)),
                mag_score=float(row.get('mag_score', 0)),
                mag_bias=str(row.get('mag_mag_bias', '')),
                mag_p_abs2=float(row.get('mag_p_abs2', 0)),
                mag_p_abs3=float(row.get('mag_p_abs3', 0)),
                mag_mean_abs=float(row.get('mag_mean_abs', 0)),
                trend_score=float(row.get('trend_score', 0)),
                trend_direction=str(row.get('trend_direction', '')),
                avg_r2=float(row.get('avg_r2', 0)),
                avg_ha_score=float(row.get('avg_ha_score', 0)),
                total_days=int(row.get('total_days', 0)),
                up_days=int(row.get('up_days', 0)),
                down_days=int(row.get('down_days', 0)),
                run_date=today
            )
            db.add(entry)

        db.commit()
        db.close()
        logger.info(f"[startup-ranker] Stored {len(df)} rankings for {today}")
    except Exception as e:
        logger.error(f"[startup-ranker] Failed: {e}")

@app.get("/analytics")
async def analytics(db: Session = Depends(get_db)):
    if not db:
        return {"error": "Database unavailable", "backend": "none"}

    from sqlalchemy import func, desc
    total = db.query(func.count(QueryLog.id)).scalar()
    avg_confidence = db.query(func.avg(QueryLog.confidence_score)).scalar()
    avg_latency = db.query(func.avg(QueryLog.latency_ms)).scalar()
    by_type = db.query(
        QueryLog.query_type,
        func.count(QueryLog.id).label("count")
    ).group_by(QueryLog.query_type).all()
    by_label = db.query(
        QueryLog.confidence_label,
        func.count(QueryLog.id).label("count")
    ).group_by(QueryLog.confidence_label).all()
    recent = db.query(QueryLog).order_by(desc(QueryLog.created_at)).limit(5).all()

    return {
        "total_queries": total,
        "avg_confidence": round(float(avg_confidence or 0), 3),
        "avg_latency_ms": round(float(avg_latency or 0)),
        "by_query_type": {r.query_type: r.count for r in by_type},
        "by_confidence_label": {r.confidence_label: r.count for r in by_label},
        "recent_queries": [
            {
                "query": r.query,
                "query_type": r.query_type,
                "confidence": r.confidence_label,
                "latency_ms": r.latency_ms,
                "created_at": str(r.created_at)
            }
            for r in recent
        ]
    }

@app.post("/admin/rebuild-index")
async def trigger_rebuild():
    from tasks import rebuild_index_task
    task = rebuild_index_task.delay()
    logger.info(f"Index rebuild triggered — task_id={task.id}")
    return {"status": "queued", "task_id": task.id}

@app.post("/admin/warm-cache")
async def trigger_warm_cache():
    from tasks import warm_stock_cache_task
    task = warm_stock_cache_task.delay()
    return {"status": "queued", "task_id": task.id}

@app.get("/admin/task/{task_id}")
async def get_task_status(task_id: str):
    from tasks import celery_app
    result = celery_app.AsyncResult(task_id)
    return {
        "task_id": task_id,
        "status": result.status,
        "result": result.result if result.ready() else None
    }

@app.post("/auth/register")
async def register(req: RegisterRequest, db: Session = Depends(get_db)):
    if not db:
        raise HTTPException(status_code=503, detail="Database unavailable")
    existing = db.query(User).filter(User.username == req.username).first()
    if existing:
        raise HTTPException(status_code=400, detail="Username already exists")
    user = User(username=req.username, password_hash=hash_password(req.password))
    db.add(user)
    db.commit()
    token = create_access_token({"sub": req.username})
    logger.info(f"New user registered: {req.username}")
    return {"access_token": token, "token_type": "bearer", "username": req.username}

@app.post("/auth/login")
async def login(req: LoginRequest, db: Session = Depends(get_db)):
    if not db:
        raise HTTPException(status_code=503, detail="Database unavailable")
    user = db.query(User).filter(User.username == req.username).first()
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token = create_access_token({"sub": req.username})
    logger.info(f"User logged in: {req.username}")
    return {"access_token": token, "token_type": "bearer", "username": req.username}

@app.get("/auth/me")
async def get_me(username: str = Depends(require_auth)):
    return {"username": username}


@app.post("/admin/run-ranker")
async def trigger_ranker():
    try:
        from tasks import run_daily_rank_task
        task = run_daily_rank_task.delay()
        return {"status": "queued", "task_id": task.id}
    except Exception as e:
        return {"error": str(e)}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 7860)), reload=False)