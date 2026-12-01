from datetime import date, datetime, timedelta, timezone

import pandas as pd

import jobs
from database import ChatLog, JobRun, RankingRun, SessionLocal, utcnow
from rankings import IST, latest_expected_session, latest_ranking, save_run


def frame(count=3, as_of=date(2026, 11, 27)):
    return pd.DataFrame([{
        "Rank": i + 1, "symbol": f"S{i}", "data_as_of": as_of, "combined_score": 90 - i,
        "mag_norm": 1, "trend_norm": 1, "mag_score": 1, "mag_mag_bias": "BOTH SIDES",
        "mag_p_abs2": 0.1, "mag_p_abs3": 0.0, "mag_mean_abs": 1.0, "trend_score": 1,
        "trend_direction": "UP", "avg_r2": 0.5, "avg_ha_score": 0.2, "total_days": 40,
        "up_days": 20, "down_days": 20,
    } for i in range(count)])


def utc(text):
    return datetime.fromisoformat(text).replace(tzinfo=IST).astimezone(timezone.utc).replace(tzinfo=None)


def add_job(db, name, status, started):
    db.add(JobRun(name=name, status=status, started_at=started,
                  finished_at=None if status == "running" else started))
    db.commit()


def test_expected_session_skips_weekends_and_waits_for_the_close():
    at = lambda text: latest_expected_session(datetime.fromisoformat(text).replace(tzinfo=IST))
    assert at("2026-11-30T10:00") == date(2026, 11, 27)  # Monday morning
    assert at("2026-11-30T16:00") == date(2026, 11, 30)
    assert at("2026-11-29T12:00") == date(2026, 11, 27)  # Sunday


def test_latest_ranking_is_one_complete_run(db):
    save_run(db, frame(2, date(2026, 11, 20)), 208)
    save_run(db, frame(3), 208)
    db.add(RankingRun(run_id="broken", run_date=date(2030, 1, 1), status="failed",
                      algorithm_version="x"))
    db.commit()
    ranking = latest_ranking(db, datetime(2026, 11, 28, 12, tzinfo=IST))
    assert ranking["as_of"] == "2026-11-27" and len(ranking["rows"]) == 3
    assert ranking["stale"] is False
    assert latest_ranking(db, datetime(2026, 12, 2, 18, tzinfo=IST))["stale"] is True


def test_only_one_job_of_a_kind_runs(db):
    first = jobs.claim("rank")
    assert first and jobs.claim("rank") is None
    assert jobs.claim("refresh")


def test_an_abandoned_job_expires(db):
    add_job(db, "rank", "running", utcnow() - timedelta(hours=2))
    assert jobs.claim("rank") is not None


def test_job_outcome_is_recorded(db, monkeypatch):
    monkeypatch.setitem(jobs.JOBS, "refresh", lambda: "done")
    assert jobs.run_job("refresh") == "success"

    def boom():
        raise RuntimeError("provider down")

    monkeypatch.setitem(jobs.JOBS, "refresh", boom)
    assert jobs.run_job("refresh") == "failed"
    with SessionLocal() as session:
        assert [j.status for j in session.query(JobRun).order_by(JobRun.id)] == ["success", "failed"]


def test_thin_ranking_is_not_published(db, monkeypatch):
    monkeypatch.setattr(jobs.ranker, "run", lambda _universe: frame(5))
    assert jobs.run_job("rank") == "failed"
    assert latest_ranking(db) is None


def test_partial_refresh_is_judged_by_coverage(db, monkeypatch):
    def fetch(symbol):
        raise jobs.providers.ProviderError("down")

    monkeypatch.setattr(jobs.providers, "fetch_yahoo", fetch)
    assert jobs.run_job("refresh") == "failed"


def test_everything_is_due_on_a_new_install(db):
    assert jobs.due_jobs(db, utc("2026-11-30T10:00")) == ["refresh", "rank"]


def test_running_and_recently_failed_jobs_are_not_requeued(db):
    now = utc("2026-11-30T10:00")
    add_job(db, "refresh", "running", now - timedelta(minutes=1))
    add_job(db, "rank", "failed", now - timedelta(minutes=5))
    assert jobs.due_jobs(db, now) == []
    assert jobs.due_jobs(db, now + timedelta(hours=1)) == ["refresh", "rank"]


def test_ranking_runs_once_per_session_even_on_a_holiday(db):
    save_run(db, frame(), 208)  # data as of Friday 27 November
    add_job(db, "refresh", "success", utc("2026-11-30T15:50"))
    after_close = utc("2026-11-30T16:00")
    add_job(db, "rank", "success", utc("2026-11-27T16:00"))
    assert jobs.due_jobs(db, after_close) == ["rank"]
    # Ran after Monday's close but the market was shut, so the date did not move.
    add_job(db, "rank", "success", utc("2026-11-30T15:55"))
    assert jobs.due_jobs(db, after_close) == []


def test_shutdown_releases_the_job(db):
    job_id = jobs.claim("rank")
    jobs.release(job_id)
    assert jobs.claim("rank") is not None


def test_old_chat_logs_are_removed(db):
    for age in (1, 40):
        db.add(ChatLog(request_id=str(age), question="q", status="answered", cached=False,
                       latency_ms=1, created_at=utcnow() - timedelta(days=age)))
    db.commit()
    jobs.prune_chat_log(db)
    assert [row.request_id for row in db.query(ChatLog)] == ["1"]


def test_worker_runs_a_submitted_job_once(db, monkeypatch):
    import threading
    done = threading.Event()
    calls = []
    monkeypatch.setitem(jobs.JOBS, "refresh", lambda: calls.append(1) or done.set() or "ok")
    worker = jobs.Worker()
    assert worker.submit("refresh") is True
    assert worker.submit("refresh") is False
    worker.start(scheduled=False)
    try:
        assert done.wait(5)
    finally:
        worker.stop()
    assert calls == [1]
