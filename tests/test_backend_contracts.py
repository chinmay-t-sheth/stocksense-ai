from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from auth import create_access_token, get_token_payload, is_admin_token
import pytest
from database import Base, RankingRun, StockRanking
from ranker import get_rankings_from_db
from tasks import celery_app


def test_admin_claim_is_required():
    secret = "test-secret-that-is-at-least-32-bytes"
    regular = create_access_token({"sub": "user", "is_admin": False}, secret=secret)
    admin = create_access_token({"sub": "admin", "is_admin": True}, secret=secret)
    assert get_token_payload(regular, secret=secret)["sub"] == "user"
    assert not is_admin_token(regular, secret=secret)
    assert is_admin_token(admin, secret=secret)


def test_short_jwt_secret_is_rejected():
    with pytest.raises(RuntimeError):
        create_access_token({"sub": "user"}, secret="too-short")


def test_rankings_come_from_one_latest_complete_run():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    with Session() as db:
        old = RankingRun(run_id="old", run_date=date(2026, 1, 1), status="complete", algorithm_version="2")
        failed = RankingRun(run_id="failed", run_date=date(2026, 1, 3), status="failed", algorithm_version="2")
        latest = RankingRun(run_id="latest", run_date=date(2026, 1, 2), status="complete", algorithm_version="2")
        db.add_all([old, failed, latest])
        db.add_all([
            StockRanking(run_id="old", symbol="TCS", rank=1, run_date=date(2026, 1, 1), combined_score=90),
            StockRanking(run_id="latest", symbol="INFY", rank=1, run_date=date(2026, 1, 2), combined_score=95),
            StockRanking(run_id="failed", symbol="BAD", rank=1, run_date=date(2026, 1, 3), combined_score=100),
        ])
        db.commit()
        rows = get_rankings_from_db(db, top_n=10, target_date=date(2026, 1, 4))
    assert [row["symbol"] for row in rows] == ["INFY"]
    assert rows[0]["run_id"] == "latest"
    assert rows[0]["as_of"] == "2026-01-02"


def test_daily_rank_schedule_is_930_ist():
    schedule = celery_app.conf.beat_schedule["daily-stock-ranking"]["schedule"]
    assert str(schedule).startswith("<crontab: 30 9")
