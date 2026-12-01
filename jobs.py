"""Background work: refreshing company data and publishing the intraday ranking.

One worker thread runs jobs one at a time. The database allows only one
"running" row per job, so a manual command and the server cannot overlap.
"""

import logging
import queue
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta, timezone

import httpx
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

import providers
import ranker
from config import settings
from database import ChatLog, JobRun, SessionLocal, utcnow
from rankings import IST, RESULTS_READY, latest_expected_session, latest_ranking, save_run
from store import save_company
from universe import SYMBOLS

logger = logging.getLogger("stocksense.jobs")

TIMEOUTS = {"refresh": timedelta(minutes=20), "rank": timedelta(minutes=60)}
RETRY_AFTER_FAILURE = {"refresh": timedelta(minutes=15), "rank": timedelta(minutes=30)}
MIN_REFRESH_SHARE = 0.5
MIN_RANKING_SHARE = 0.8
FETCH_WORKERS = 4


def claim(name: str) -> int | None:
    """Mark a job as running. Returns None if it is already running."""
    with SessionLocal() as db:
        db.execute(update(JobRun).where(
            JobRun.name == name, JobRun.status == "running",
            JobRun.started_at < utcnow() - TIMEOUTS[name],
        ).values(status="failed", finished_at=utcnow(), detail="Timed out or interrupted"))
        db.commit()
        job = JobRun(name=name, status="running", started_at=utcnow())
        db.add(job)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return None
        return job.id


def finish(job_id: int, status: str, detail: str) -> None:
    with SessionLocal() as db:
        db.execute(update(JobRun).where(JobRun.id == job_id).values(
            status=status, finished_at=utcnow(), detail=detail[:1000]))
        db.commit()


def refresh_fundamentals() -> str:
    """Fetch every covered company. Failures keep their previous figures."""
    with httpx.Client(timeout=15, follow_redirects=True,
                      headers={"User-Agent": "Mozilla/5.0"}) as client:
        def fetch(symbol: str):
            try:
                figures = providers.fetch_yahoo(symbol)
            except providers.ProviderError as exc:
                logger.warning("%s", exc)
                return symbol, None, None
            try:
                ratios = providers.fetch_screener(symbol, client, figures["pe"])
            except Exception:
                logger.exception("Screener parsing failed for %s", symbol)
                ratios = None
            return symbol, figures, ratios

        with ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
            fetched = list(pool.map(fetch, SYMBOLS))

    updated, ratio_failures, failed = 0, 0, []
    with SessionLocal() as db:
        for symbol, figures, ratios in fetched:
            if figures is None:
                failed.append(symbol)
                continue
            save_company(db, symbol, figures, ratios)
            updated += 1
            ratio_failures += ratios is None
    detail = f"Updated {updated} of {len(SYMBOLS)} companies; ratios missing for {ratio_failures}."
    if failed:
        detail += f" Failed: {', '.join(failed[:15])}."
    if updated < len(SYMBOLS) * MIN_REFRESH_SHARE:
        raise RuntimeError(detail)
    return detail


def run_ranking() -> str:
    universe = ranker.RANKER_SYMBOLS
    frame = ranker.run(universe)
    count = 0 if frame is None else len(frame)
    if count < len(universe) * MIN_RANKING_SHARE:
        # Publishing a thin ranking would mislead; the previous run stays visible.
        raise RuntimeError(f"Only {count} of {len(universe)} stocks had usable data; "
                           "nothing was published")
    with SessionLocal() as db:
        save_run(db, frame, len(universe))
    return f"Published {count} of {len(universe)} stocks."


JOBS = {"refresh": refresh_fundamentals, "rank": run_ranking}


def release(job_id: int) -> None:
    """Free a job interrupted by shutdown so it can run again immediately."""
    with SessionLocal() as db:
        db.execute(update(JobRun).where(JobRun.id == job_id, JobRun.status == "running").values(
            status="cancelled", finished_at=utcnow(), detail="Stopped by server shutdown"))
        db.commit()


def run_job(name: str, on_claim=None) -> str:
    """Run one job now. Returns success, failed or already_running."""
    job_id = claim(name)
    if job_id is None:
        return "already_running"
    if on_claim:
        on_claim(job_id)
    logger.info("Job %s started", name)
    try:
        detail = JOBS[name]()
    except Exception as exc:
        logger.exception("Job %s failed", name)
        finish(job_id, "failed", str(exc))
        return "failed"
    finish(job_id, "success", detail)
    logger.info("Job %s finished: %s", name, detail)
    return "success"


def _last(db, name: str, status: str | None = None) -> JobRun | None:
    statement = select(JobRun).where(JobRun.name == name)
    if status:
        statement = statement.where(JobRun.status == status)
    return db.scalars(statement.order_by(JobRun.started_at.desc(), JobRun.id.desc())
                      .limit(1)).first()


def _blocked(db, name: str, now: datetime) -> bool:
    """True while the job is running elsewhere or is waiting after a failure."""
    last = _last(db, name)
    if last is None:
        return False
    if last.status == "running":
        return now - last.started_at < TIMEOUTS[name]
    return bool(last.status == "failed" and last.finished_at
                and now - last.finished_at < RETRY_AFTER_FAILURE[name])


def due_jobs(db, now: datetime | None = None) -> list[str]:
    """Which jobs should run at this moment. `now` is naive UTC."""
    now = now or utcnow()
    due = []
    success = _last(db, "refresh", "success")
    interval = timedelta(minutes=settings.data_refresh_minutes)
    if (success is None or now - success.started_at >= interval) \
            and not _blocked(db, "refresh", now):
        due.append("refresh")

    local = now.replace(tzinfo=timezone.utc).astimezone(IST)
    ranking = latest_ranking(db, local)
    if not _blocked(db, "rank", now):
        if ranking is None:
            due.append("rank")
        elif ranking["stale"]:
            # Run once per expected session. On an exchange holiday the data does
            # not advance, and this prevents repeating the run all day.
            ready = datetime.combine(latest_expected_session(local),
                                     time(RESULTS_READY.hour, RESULTS_READY.minute), IST)
            ready_utc = ready.astimezone(timezone.utc).replace(tzinfo=None)
            last = _last(db, "rank", "success")
            if last is None or last.started_at < ready_utc:
                due.append("rank")
    return due


def prune_chat_log(db) -> None:
    cutoff = utcnow() - timedelta(days=settings.chat_log_retention_days)
    db.execute(delete(ChatLog).where(ChatLog.created_at < cutoff))
    db.commit()


class Worker:
    """Runs queued jobs, and due jobs when scheduling is enabled."""

    CHECK_EVERY_SECONDS = 60

    def __init__(self):
        self._queue: queue.Queue = queue.Queue()
        self._pending: set[str] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._scheduled = False
        self._current: int | None = None

    def start(self, scheduled: bool) -> None:
        self._scheduled = scheduled
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="stocksense-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._queue.put(None)
        if self._thread:
            self._thread.join(timeout=2)
        if self.running and self._current is not None:
            release(self._current)

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def submit(self, name: str) -> bool:
        """Queue a job. Returns False if it is already queued or running here."""
        with self._lock:
            if name in self._pending:
                return False
            self._pending.add(name)
        self._queue.put(name)
        return True

    def _claimed(self, job_id: int) -> None:
        self._current = job_id

    def _tick(self) -> None:
        with SessionLocal() as db:
            prune_chat_log(db)
            for name in due_jobs(db):
                self.submit(name)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self._scheduled and self._queue.empty():
                    self._tick()
                name = self._queue.get(timeout=self.CHECK_EVERY_SECONDS)
            except queue.Empty:
                continue
            except Exception:
                logger.exception("Scheduler check failed")
                self._stop.wait(self.CHECK_EVERY_SECONDS)
                continue
            if name is None:
                continue
            try:
                run_job(name, on_claim=self._claimed)
            except Exception:
                logger.exception("Job %s could not be run", name)
                self._stop.wait(self.CHECK_EVERY_SECONDS)
            finally:
                self._current = None
                with self._lock:
                    self._pending.discard(name)


worker = Worker()
