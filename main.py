"""HTTP API and static web interface."""

import json
import logging
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from sqlalchemy import func, select
from sse_starlette.sse import EventSourceResponse

import chat
import llm
from config import BASE_DIR, settings
from database import ChatLog, JobRun, SessionLocal, database_ok, run_migrations
from jobs import JOBS, worker
from market import PERIODS, MarketDataError, price_history
from rankings import latest_ranking
from security import SecurityHeaders, require_admin
from store import iso_utc, load_companies, seed_from_snapshot
from universe import SYMBOL_SET

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("stocksense")

VERSION = "3.0.0"
MAX_HISTORY = 6
FRONTEND = BASE_DIR / "frontend"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    run_migrations()
    with SessionLocal() as db:
        seeded = seed_from_snapshot(db)
    if seeded:
        logger.info("Loaded %d companies from the saved snapshot", seeded)
    if not llm.model.configured:
        logger.warning("GROQ_API_KEY is not set: the Ask page is disabled, other pages work")
    worker.start(scheduled=settings.scheduler_enabled)
    try:
        yield
    finally:
        worker.stop()
        await llm.model.close()


# In-memory limits are correct for the supported single-process deployment.
limiter = Limiter(key_func=get_remote_address, storage_uri="memory://")

app = FastAPI(title="StockSense", version=VERSION, lifespan=lifespan)
app.state.limiter = limiter
app.add_middleware(SecurityHeaders)
app.mount("/static", StaticFiles(directory=FRONTEND), name="static")


@app.exception_handler(RateLimitExceeded)
async def too_many_requests(_request: Request, _exc: RateLimitExceeded):
    return JSONResponse({"detail": "Too many requests. Wait a minute and try again."},
                        status_code=429, headers={"Retry-After": "60"})


class Turn(BaseModel):
    """An earlier question and the companies it showed. Answers are never sent back."""

    question: str = Field(min_length=1, max_length=500)
    symbols: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("symbols")
    @classmethod
    def covered_only(cls, values: list[str]) -> list[str]:
        return [value for value in values if value in SYMBOL_SET]


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    history: list[Turn] = Field(default_factory=list, max_length=MAX_HISTORY)

    @field_validator("question")
    @classmethod
    def not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("question must not be blank")
        return value


def _symbol(symbol: str) -> str:
    symbol = symbol.upper()
    if symbol not in SYMBOL_SET:
        raise HTTPException(status_code=404, detail=f"{symbol} is not a covered company.")
    return symbol


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(FRONTEND / "index.html")


@app.get("/health/live")
def live():
    return {"status": "alive", "version": VERSION}


@app.get("/health/ready")
def ready():
    companies = 0
    database = database_ok()
    if database:
        try:
            with SessionLocal() as db:
                companies = len(load_companies(db))
        except Exception:
            logger.exception("Readiness data check failed")
    is_ready = database and companies > 0
    body = {"status": "ready" if is_ready else "not_ready", "database": database,
            "companies": companies, "written_answers": llm.model.configured}
    return JSONResponse(body, status_code=200 if is_ready else 503)


@app.get("/api/status")
def status():
    with SessionLocal() as db:
        companies = load_companies(db)
        ranking = latest_ranking(db)
        running = list(db.scalars(select(JobRun.name).where(JobRun.status == "running")))
    fetched = sorted(c["fetched_at"] for c in companies)
    return {
        "written_answers": llm.model.configured,
        "companies": len(companies),
        "snapshot_companies": sum(c["source"] == "snapshot" for c in companies),
        "stale_companies": sum(c["stale"] for c in companies),
        "oldest_data": fetched[0] if fetched else None,
        "newest_data": fetched[-1] if fetched else None,
        "ranking": None if ranking is None else {
            key: ranking[key] for key in ("as_of", "stale", "result_count", "universe_size")},
        "running_jobs": running,
    }


@app.get("/api/companies")
def companies():
    with SessionLocal() as db:
        records = load_companies(db)
    return {"companies": [{k: v for k, v in record.items() if k != "summary"}
                          for record in records]}


@app.get("/api/companies/{symbol}")
def company(symbol: str):
    symbol = _symbol(symbol)
    with SessionLocal() as db:
        for record in load_companies(db):
            if record["symbol"] == symbol:
                return record
    raise HTTPException(status_code=503, detail="No data is stored for this company yet.")


@app.get("/api/companies/{symbol}/history")
@limiter.limit("60/minute")
def history(request: Request, symbol: str, period: Literal[PERIODS] = "3mo"):
    try:
        return price_history(_symbol(symbol), period)
    except MarketDataError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/rankings")
def rankings(limit: int = Query(default=250, ge=1, le=250)):
    with SessionLocal() as db:
        ranking = latest_ranking(db)
    if ranking is None:
        return {"ranking": None}
    return {"ranking": {**ranking, "rows": ranking["rows"][:limit]}}


@app.post("/api/chat")
@limiter.limit(settings.chat_rate_limit)
async def ask(request: Request, body: ChatRequest):
    turns = [turn.model_dump() for turn in body.history]

    async def events():
        async for event, payload in chat.answer(body.question, turns):
            yield {"event": event, "data": json.dumps(payload, ensure_ascii=False)}

    return EventSourceResponse(events(), headers={"Cache-Control": "no-store",
                                                  "X-Accel-Buffering": "no"})


@app.post("/api/admin/jobs/{name}", status_code=202, dependencies=[Depends(require_admin)])
@limiter.limit("10/minute")
def start_job(request: Request, name: str):
    if name not in JOBS:
        raise HTTPException(status_code=404, detail=f"Unknown job. Choose: {', '.join(JOBS)}.")
    if not worker.running:
        raise HTTPException(status_code=503, detail="The background worker is not running.")
    queued = worker.submit(name)
    return {"job": name, "status": "queued" if queued else "already_queued"}


@app.get("/api/admin/jobs", dependencies=[Depends(require_admin)])
@limiter.limit("30/minute")
def job_history(request: Request):
    with SessionLocal() as db:
        runs = db.scalars(select(JobRun).order_by(JobRun.id.desc()).limit(20))
        return {"jobs": [{
            "id": run.id, "name": run.name, "status": run.status,
            "started_at": iso_utc(run.started_at), "finished_at": iso_utc(run.finished_at),
            "detail": run.detail,
        } for run in runs]}


@app.get("/api/admin/analytics", dependencies=[Depends(require_admin)])
@limiter.limit("30/minute")
def analytics(request: Request):
    with SessionLocal() as db:
        def grouped(column) -> dict:
            rows = db.execute(select(column, func.count()).group_by(column))
            return {str(key or "none"): count for key, count in rows}

        total, average = db.execute(
            select(func.count(ChatLog.id), func.avg(ChatLog.latency_ms))).one()
        recent = db.scalars(select(ChatLog).order_by(ChatLog.id.desc()).limit(20))
        return {
            "retention_days": settings.chat_log_retention_days,
            "total_questions": total,
            "average_latency_ms": round(float(average or 0)),
            "by_status": grouped(ChatLog.status),
            "by_intent": grouped(ChatLog.intent),
            "by_verification": grouped(ChatLog.verification),
            "recent": [{
                "request_id": entry.request_id, "question": entry.question,
                "intent": entry.intent, "status": entry.status,
                "verification": entry.verification, "cached": entry.cached,
                "latency_ms": entry.latency_ms, "created_at": iso_utc(entry.created_at),
            } for entry in recent],
        }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=settings.port, proxy_headers=True,
                forwarded_allow_ips=settings.forwarded_allow_ips)
