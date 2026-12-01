"""Publishing and reading intraday ranking runs."""

import uuid
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from database import RankingRun, StockRanking, utcnow
from store import iso_utc

IST = ZoneInfo("Asia/Kolkata")
# The ranking is computed after this time, once the 15:30 close has settled.
RESULTS_READY = time(15, 45)
ALGORITHM_VERSION = "2.2"


def ist_now() -> datetime:
    return datetime.now(IST)


def latest_expected_session(now: datetime | None = None) -> date:
    """The most recent weekday whose data should be available.

    Exchange holidays are not modelled, so after a holiday this can be one day
    ahead of the data. The UI therefore says "may be out of date".
    """
    now = (now or ist_now()).astimezone(IST)
    day = now.date()
    if now.time() < RESULTS_READY:
        day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def save_run(db, frame, universe_size: int) -> str:
    """Store one complete run in a single transaction, so readers never see part of it."""
    run_id = str(uuid.uuid4())
    today = ist_now().date()
    as_of = frame["data_as_of"].iloc[0]
    now = utcnow()
    db.add(RankingRun(
        run_id=run_id, run_date=today, as_of_date=as_of, status="complete",
        algorithm_version=ALGORITHM_VERSION, universe_size=universe_size,
        result_count=len(frame), failure_count=universe_size - len(frame),
        started_at=now, completed_at=now,
    ))
    for row in frame.to_dict(orient="records"):
        db.add(StockRanking(
            run_id=run_id, run_date=today, ranked_at=now,
            symbol=str(row["symbol"]), rank=int(row["Rank"]),
            combined_score=float(row["combined_score"]),
            mag_norm=float(row["mag_norm"]), trend_norm=float(row["trend_norm"]),
            mag_score=float(row["mag_score"]), mag_bias=str(row["mag_mag_bias"]),
            mag_p_abs2=float(row["mag_p_abs2"]), mag_p_abs3=float(row["mag_p_abs3"]),
            mag_mean_abs=float(row["mag_mean_abs"]),
            trend_score=float(row["trend_score"]), trend_direction=str(row["trend_direction"]),
            avg_r2=float(row["avg_r2"]), avg_ha_score=float(row["avg_ha_score"]),
            total_days=int(row["total_days"]), up_days=int(row["up_days"]),
            down_days=int(row["down_days"]),
        ))
    db.commit()
    return run_id


def latest_ranking(db, now: datetime | None = None) -> dict | None:
    """The newest complete run with all of its rows, or None."""
    run = db.scalars(
        select(RankingRun).where(RankingRun.status == "complete")
        .order_by(RankingRun.run_date.desc(), RankingRun.completed_at.desc()).limit(1)
    ).first()
    if run is None:
        return None
    rows = db.scalars(
        select(StockRanking).where(StockRanking.run_id == run.run_id).order_by(StockRanking.rank)
    )
    as_of = run.as_of_date or run.run_date
    return {
        "as_of": as_of.isoformat(),
        "completed_at": iso_utc(run.completed_at),
        "stale": as_of < latest_expected_session(now),
        "universe_size": run.universe_size,
        "result_count": run.result_count,
        "algorithm_version": run.algorithm_version,
        "rows": [{
            "rank": r.rank, "symbol": r.symbol, "combined_score": r.combined_score,
            "mag_norm": r.mag_norm, "trend_norm": r.trend_norm, "mag_bias": r.mag_bias,
            "trend_direction": r.trend_direction, "avg_r2": r.avg_r2,
            "avg_ha_score": r.avg_ha_score, "mag_p_abs2": r.mag_p_abs2,
        } for r in rows],
    }
