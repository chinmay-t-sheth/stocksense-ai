import os
import asyncio
import logging
import json
import hashlib
from contextlib import asynccontextmanager
from fastapi import FastAPI, BackgroundTasks, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from sse_starlette.sse import EventSourceResponse
from pydantic import BaseModel, Field, field_validator
from agent import run_query, stream_query_events
from rag import build_index, retrieval_backend_status
from data import STOCKS, fetch_multiple_async, get_snapshot_data
from dotenv import load_dotenv
from cache import cache
import yfinance as yf
from database import get_db, QueryLog, StockCache, User, database_available
from sqlalchemy.orm import Session
from fastapi import Depends
import time
from datetime import datetime, timedelta
from typing import Literal
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from fastapi import Request
from auth import (
    hash_password, verify_password,
    create_access_token, get_current_user, require_auth, require_admin
)

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s — %(message)s"
)
logger = logging.getLogger("stocksense")

if not os.getenv("GROQ_API_KEY"):
    logger.warning("GROQ_API_KEY is not configured; AI query endpoints will be unavailable")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await startup_event()
    yield


app = FastAPI(title="StockSense AI", version="2.1.0", lifespan=lifespan)

if database_available(max_age_seconds=0):
    logger.info("Database connected. Schema changes are managed by Alembic.")
else:
    logger.warning("Database unavailable — running without persistence")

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

class HistoryTurn(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    answer: str = Field(..., min_length=1, max_length=10000)

    @field_validator("query", "answer")
    @classmethod
    def fields_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("history fields must not be blank")
        return value


class QueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    history: list[HistoryTurn] = Field(default_factory=list, max_length=8)
    session_id: str | None = Field(default=None, min_length=8, max_length=64)

    @field_validator("query")
    @classmethod
    def query_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("query must not be blank")
        return value

    def history_payload(self) -> list[dict]:
        return [turn.model_dump() for turn in self.history]

class IndexRequest(BaseModel):
    symbols: list = Field(default_factory=lambda: list(STOCKS), max_length=50)

class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=6)

    @field_validator("username")
    @classmethod
    def username_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 3:
            raise ValueError("username must contain at least 3 non-whitespace characters")
        return value

class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=50)
    password: str

    @field_validator("username")
    @classmethod
    def username_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("username must not be blank")
        return value

@app.get("/")
async def root():
    return FileResponse("frontend/index.html")

@app.post("/query")
@limiter.limit("20/minute")
async def query_endpoint(request: Request, req: QueryRequest, db: Session = Depends(get_db),
                         username: str | None = Depends(get_current_user)):
    logger.info(f"Query received: {req.query}")
    start_time = time.time()

    history = req.history_payload()
    cached = cache.get(req.query, history)
    if cached:
        logger.info(f"Cache hit for: {req.query}")
        if db:
            try:
                confidence = cached.get("confidence", {})
                db.add(QueryLog(
                    session_id=req.session_id or hashlib.sha256(req.query.encode()).hexdigest()[:64],
                    username=username,
                    query=req.query,
                    query_type=cached.get("query_type"),
                    answer=cached.get("answer", ""),
                    confidence_score=confidence.get("confidence_score"),
                    confidence_label=confidence.get("confidence_label"),
                    latency_ms=int((time.time() - start_time) * 1000),
                ))
                db.commit()
            except Exception as e:
                db.rollback()
                logger.warning(f"Cached query log failed: {e}")
        return cached

    try:
        result = await asyncio.to_thread(run_query, req.query, history)
        latency_ms = int((time.time() - start_time) * 1000)
        logger.info(f"Query answered: confidence={result['evaluation']['confidence_label']} latency={latency_ms}ms")

        if db:
            try:
                log_entry = QueryLog(
                    session_id=req.session_id or hashlib.sha256(req.query.encode()).hexdigest()[:64],
                    username=username,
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
        cache.set(req.query, history, response)
        return response

    except Exception as e:
        logger.error(f"Query failed: {e}")
        raise HTTPException(status_code=503, detail="Query service unavailable") from e

@app.get("/cache/stats")
async def cache_stats():
    return cache.stats()

@app.delete("/cache")
async def clear_cache(_: str = Depends(require_admin)):
    cache.clear()
    logger.info("Cache cleared")
    return {"status": "cleared"}

@app.post("/query/stream")
@limiter.limit("20/minute")
async def query_stream(request: Request, req: QueryRequest, db: Session = Depends(get_db),
                       username: str | None = Depends(get_current_user)):
    logger.info(f"Stream query: {req.query}")
    start_time = time.time()
    history = req.history_payload()
    cached = cache.get(req.query, history)

    async def event_generator():
        try:
            if cached:
                if db:
                    try:
                        confidence = cached.get("confidence", {})
                        session_id = req.session_id or hashlib.sha256(req.query.encode()).hexdigest()[:64]
                        db.add(QueryLog(
                            session_id=session_id,
                            username=username,
                            query=req.query,
                            query_type=cached.get("query_type"),
                            answer=cached.get("answer", ""),
                            confidence_score=confidence.get("confidence_score"),
                            confidence_label=confidence.get("confidence_label"),
                            latency_ms=int((time.time() - start_time) * 1000),
                        ))
                        db.commit()
                    except Exception as exc:
                        db.rollback()
                        logger.warning(f"Cached stream query log failed: {exc}")
                yield {
                    "event": "token",
                    "data": json.dumps({"t": cached["answer"]}),
                }
                yield {
                    "event": "done",
                    "data": json.dumps({
                        "query_type": cached["query_type"],
                        "confidence": cached["confidence"],
                        "history": cached["history"],
                        "cached": True,
                    }),
                }
                return

            iterator = iter(stream_query_events(req.query, history))

            def next_event():
                try:
                    return next(iterator)
                except StopIteration:
                    return None

            while True:
                event = await asyncio.to_thread(next_event)
                if event is None:
                    break
                if await request.is_disconnected():
                    break
                if event["type"] == "token":
                    yield {"event": "token", "data": json.dumps({"t": event["text"]})}
                    continue

                result = event["result"]
                response = {
                    "answer": result["answer"],
                    "query_type": result["query_type"],
                    "confidence": result["evaluation"],
                    "history": result["history"],
                }
                cache.set(req.query, history, response)
                if db:
                    try:
                        session_id = req.session_id or hashlib.sha256(req.query.encode()).hexdigest()[:64]
                        db.add(QueryLog(
                            session_id=session_id, username=username, query=req.query,
                            query_type=result["query_type"], answer=result["answer"],
                            confidence_score=result["evaluation"]["confidence_score"],
                            confidence_label=result["evaluation"]["confidence_label"],
                            latency_ms=int((time.time() - start_time) * 1000),
                        ))
                        db.commit()
                    except Exception as exc:
                        db.rollback()
                        logger.warning(f"Stream query log failed: {exc}")
                yield {
                    "event": "done",
                    "data": json.dumps({
                        "query_type": result["query_type"],
                        "confidence": result["evaluation"],
                        "history": result["history"],
                        "cached": False,
                    }),
                }
        except Exception as e:
            logger.error(f"Stream error: {e}")
            yield {"event": "error", "data": json.dumps({"detail": "Query service unavailable"})}

    return EventSourceResponse(event_generator())

@app.post("/index")
async def index_endpoint(req: IndexRequest, background_tasks: BackgroundTasks,
                         _: str = Depends(require_admin)):
    unsupported = [symbol for symbol in req.symbols if symbol not in STOCKS]
    if unsupported:
        raise HTTPException(status_code=422, detail=f"Unsupported symbols: {unsupported}")
    logger.info(f"Indexing {len(req.symbols)} stocks")
    background_tasks.add_task(build_index, req.symbols)
    return {"status": "indexing started", "symbols": req.symbols}

@app.get("/stocks")
async def list_stocks():
    return {"stocks": STOCKS}

@app.get("/stocks/rank")
async def get_stock_rankings(top: int = 20, db: Session = Depends(get_db)):
    top = max(1, min(top, 200))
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
        raise HTTPException(status_code=404, detail=f"{symbol} not supported")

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
    if data.get("error") or data.get("current_price") is None:
        fallback = get_snapshot_data(symbol, data.get("error", "live response incomplete"))
        if fallback:
            data = fallback
        else:
            raise HTTPException(status_code=503, detail="Market data unavailable")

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
    return {
        "status": "ok",
        "stocks_configured": len(STOCKS),
        "version": "2.1.0",
        "database": "up" if database_available() else "down",
    }


@app.get("/live")
async def live():
    return {"status": "alive"}


@app.get("/ready")
async def ready():
    groq_configured = bool(os.getenv("GROQ_API_KEY"))
    details = {
        "groq_configured": groq_configured,
        "database": "up" if database_available() else "optional-unavailable",
        "redis": "up" if cache._redis_available else "memory-fallback",
        "retrieval": retrieval_backend_status(),
    }
    if not groq_configured:
        raise HTTPException(status_code=503, detail={"status": "not_ready", **details})
    return {"status": "ready", **details}

@app.get("/stocks/{symbol}/history")
async def get_stock_history(symbol: str, period: Literal["1mo", "3mo", "6mo", "1y"] = "3mo"):
    symbol = symbol.upper()
    if symbol not in STOCKS:
        raise HTTPException(status_code=404, detail=f"{symbol} not supported")

    try:
        def fetch_history():
            return yf.Ticker(f"{symbol}.NS").history(period=period)
        hist = await asyncio.to_thread(fetch_history)
        if hist.empty:
            raise HTTPException(status_code=404, detail="No data available")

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
        if isinstance(e, HTTPException):
            raise
        logger.error(f"History fetch failed for {symbol}: {e}")
        raise HTTPException(status_code=503, detail="Market data unavailable") from e

async def startup_event():
    if not os.path.exists("./chroma_db") or not os.listdir("./chroma_db"):
        logger.info("Building index on startup...")
        await asyncio.to_thread(build_index, STOCKS)
        logger.info("Index built.")
    else:
        logger.info("Index found — skipping rebuild.")

    # Optionally run a startup rank only when explicitly enabled.
    try:
        from database import SessionLocal, StockRanking, database_available
        from datetime import date
        if database_available():
            db = SessionLocal()
            today = date.today()
            count = db.query(StockRanking).filter(
                StockRanking.run_date == today
            ).count()
            db.close()
            run_on_startup = os.getenv("RUN_STARTUP_RANKER", "false").lower() == "true"
            if count == 0 and run_on_startup:
                logger.info("No rankings for today — starting background quick-rank...")
                asyncio.get_event_loop().run_in_executor(None, _run_startup_ranker)
            elif count == 0:
                logger.info("No rankings for today — startup ranking disabled; waiting for scheduled/manual run.")
            else:
                logger.info(f"Found {count} rankings for today — skipping startup rank.")
    except Exception as e:
        logger.warning(f"Startup ranking check failed: {e}")


def _run_startup_ranker():
    """Run a quick rank on startup and store results in Postgres."""
    try:
        from ranker import QUICK_RANK_SYMBOLS, run
        from database import SessionLocal, StockRanking, RankingRun, database_available
        from datetime import date
        import uuid

        if not database_available():
            return

        logger.info(f"[startup-ranker] Ranking {len(QUICK_RANK_SYMBOLS)} stocks...")
        df = run(QUICK_RANK_SYMBOLS)
        if df is None or df.empty:
            logger.warning("[startup-ranker] No results")
            return

        today = date.today()
        as_of = df["data_as_of"].dropna().min() if "data_as_of" in df else today
        if not isinstance(as_of, date):
            as_of = date.fromisoformat(str(as_of))
        db = SessionLocal()
        run_id = str(uuid.uuid4())
        run_record = RankingRun(
            run_id=run_id, run_date=today, as_of_date=as_of,
            status="running", algorithm_version="2.1",
            universe_size=len(QUICK_RANK_SYMBOLS),
        )
        db.add(run_record)

        for _, row in df.iterrows():
            entry = StockRanking(
                run_id=run_id,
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

        run_record.status = "complete"
        run_record.result_count = len(df)
        run_record.failure_count = max(0, len(QUICK_RANK_SYMBOLS) - len(df))
        run_record.completed_at = datetime.utcnow()
        db.commit()
        db.close()
        logger.info(f"[startup-ranker] Stored {len(df)} rankings for {today}")
    except Exception as e:
        logger.error(f"[startup-ranker] Failed: {e}")

@app.get("/analytics")
async def analytics(db: Session = Depends(get_db), _: str = Depends(require_admin)):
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
async def trigger_rebuild(_: str = Depends(require_admin)):
    from tasks import rebuild_index_task
    task = rebuild_index_task.delay()
    logger.info(f"Index rebuild triggered — task_id={task.id}")
    return {"status": "queued", "task_id": task.id}

@app.post("/admin/warm-cache")
async def trigger_warm_cache(_: str = Depends(require_admin)):
    from tasks import warm_stock_cache_task
    task = warm_stock_cache_task.delay()
    return {"status": "queued", "task_id": task.id}

@app.get("/admin/task/{task_id}")
async def get_task_status(task_id: str, _: str = Depends(require_admin)):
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
    username = req.username.strip().casefold()
    existing = db.query(User).filter(User.username == username).first()
    if existing:
        raise HTTPException(status_code=400, detail="Username already exists")
    user = User(username=username, password_hash=hash_password(req.password), is_admin=False)
    db.add(user)
    db.commit()
    token = create_access_token({"sub": username, "is_admin": False})
    logger.info(f"New user registered: {username}")
    return {"access_token": token, "token_type": "bearer", "username": username}

@app.post("/auth/login")
async def login(req: LoginRequest, db: Session = Depends(get_db)):
    if not db:
        raise HTTPException(status_code=503, detail="Database unavailable")
    username = req.username.strip().casefold()
    user = db.query(User).filter(User.username == username).first()
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Account is inactive")
    if len(user.password_hash) == 64:
        user.password_hash = hash_password(req.password)
        db.commit()
    token = create_access_token({"sub": username, "is_admin": bool(user.is_admin)})
    logger.info(f"User logged in: {username}")
    return {"access_token": token, "token_type": "bearer", "username": username}

@app.get("/auth/me")
async def get_me(username: str = Depends(require_auth)):
    return {"username": username}


@app.post("/admin/run-ranker")
async def trigger_ranker(_: str = Depends(require_admin)):
    try:
        from tasks import run_daily_rank_task
        task = run_daily_rank_task.delay()
        return {"status": "queued", "task_id": task.id}
    except Exception as e:
        return {"error": str(e)}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 7860)), reload=False)
