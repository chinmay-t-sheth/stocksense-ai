import os
import uuid
from celery import Celery
from celery.schedules import crontab
from dotenv import load_dotenv

load_dotenv()

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

celery_app = Celery(
    "stocksense",
    broker=REDIS_URL,
    backend=REDIS_URL
)

celery_app.conf.timezone = "Asia/Kolkata"

celery_app.conf.beat_schedule = {
    "rebuild-index-every-24h": {
        "task": "tasks.rebuild_index_task",
        "schedule": crontab(hour=2, minute=0),  # 2 AM IST daily
    },
}

@celery_app.task(bind=True, max_retries=3, default_retry_delay=60)
def rebuild_index_task(self):
    try:
        print("[celery] Starting scheduled index rebuild...")
        from rag import build_index
        from data import STOCKS
        build_index(STOCKS)
        print("[celery] Index rebuild complete.")
        return {"status": "success", "stocks": len(STOCKS)}
    except Exception as e:
        print(f"[celery] Index rebuild failed: {e}")
        raise self.retry(exc=e)

@celery_app.task
def warm_stock_cache_task():
    """Pre-warm Postgres stock cache for all 50 stocks."""
    try:
        print("[celery] Warming stock cache...")
        from data import get_stock_data, STOCKS
        results = []
        for sym in STOCKS:
            try:
                get_stock_data(sym)
                results.append(sym)
            except Exception as e:
                print(f"[celery] Failed to warm {sym}: {e}")
        print(f"[celery] Cache warmed for {len(results)} stocks")
        return {"status": "success", "warmed": len(results)}
    except Exception as e:
        return {"status": "error", "error": str(e)}
    
@celery_app.task(bind=True, max_retries=2, default_retry_delay=300)
def run_daily_rank_task(self):
    """
    Runs two-pass ranker for all 50 stocks.
    Stores results in Postgres stock_rankings table.
    Scheduled at 9:30 AM IST daily.
    """
    lock = None
    try:
        try:
            import redis
            lock = redis.from_url(REDIS_URL).lock(
                "stocksense:lock:daily-rank", timeout=60 * 60, blocking_timeout=0
            )
            if not lock.acquire(blocking=False):
                return {"status": "already_running"}
        except Exception as lock_error:
            print(f"[celery] Distributed lock unavailable: {lock_error}")
            lock = None
        print("[celery] Starting daily rank task...")
        from ranker import run, RANKER_SYMBOLS
        from database import SessionLocal, StockRanking, RankingRun
        from datetime import date, datetime

        df = run(RANKER_SYMBOLS)
        if df is None or df.empty:
            print("[celery] Ranker returned no results")
            return {"status": "no_results"}

        today = date.today()
        as_of = df["data_as_of"].dropna().min() if "data_as_of" in df else today
        if not isinstance(as_of, date):
            as_of = date.fromisoformat(str(as_of))
        db = SessionLocal()
        run_id = str(uuid.uuid4())
        run_record = RankingRun(
            run_id=run_id, run_date=today, as_of_date=as_of,
            status="running", algorithm_version="2.1",
            universe_size=len(RANKER_SYMBOLS),
        )
        db.add(run_record)

        # Insert new rankings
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
        run_record.failure_count = max(0, len(RANKER_SYMBOLS) - len(df))
        run_record.completed_at = datetime.utcnow()
        db.commit()
        db.close()
        print(f"[celery] Ranked {len(df)} stocks, stored in Postgres")
        return {"status": "success", "stocks_ranked": len(df), "date": today}

    except Exception as e:
        try:
            db.rollback()
            db.close()
        except Exception:
            pass
        print(f"[celery] Rank task failed: {e}")
        raise self.retry(exc=e)
    finally:
        if lock is not None:
            try:
                lock.release()
            except Exception:
                pass
    
celery_app.conf.beat_schedule = {
    "rebuild-index-every-24h": {
        "task": "tasks.rebuild_index_task",
        "schedule": crontab(hour=2, minute=0),
    },
    "daily-stock-ranking": {
        "task": "tasks.run_daily_rank_task",
        "schedule": crontab(hour=9, minute=30),
    },
}
