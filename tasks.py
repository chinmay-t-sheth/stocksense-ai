import os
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