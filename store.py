"""Reading and writing company fundamentals."""

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from config import BASE_DIR
from database import Fundamental, JobRun, utcnow
from metrics import METRIC_KEYS
from providers import to_number, trim_summary
from universe import SYMBOL_SET, SYMBOLS

SNAPSHOT_PATH = BASE_DIR / "stock_data_snapshot.json"
# When the bundled snapshot was committed to the repository (git commit 0373505).
SNAPSHOT_CAPTURED_AT = datetime(2026, 7, 6, 10, 53, 3)
STALE_AFTER = timedelta(hours=24)


def _snapshot_row(symbol: str, record: dict) -> Fundamental:
    ratios = record.get("screener_ratios") or {}

    def scaled(key: str, factor: float):
        value = to_number(record.get(key))
        return None if value is None else value * factor

    return Fundamental(
        symbol=symbol,
        name=record.get("name") or symbol,
        sector=record.get("sector") or None,
        industry=record.get("industry") or None,
        summary=trim_summary(record.get("summary")),
        price=to_number(record.get("current_price")),
        market_cap=scaled("market_cap", 1e-7),
        pe=to_number(record.get("pe_ratio")),
        pb=to_number(record.get("pb_ratio")),
        roe=scaled("roe", 100),
        roce=to_number(ratios.get("ROCE")),
        revenue_growth=scaled("revenue_growth", 100),
        dividend_yield=to_number(ratios.get("Dividend Yield")),
        debt_to_equity=scaled("debt_to_equity", 0.01),
        week52_high=to_number(record.get("52w_high")),
        week52_low=to_number(record.get("52w_low")),
        source="snapshot",
        fetched_at=SNAPSHOT_CAPTURED_AT,
        ratios_fetched_at=SNAPSHOT_CAPTURED_AT,
        ratios_basis="consolidated",
    )


def seed_from_snapshot(db) -> int:
    """Add a labelled snapshot row for any company that has no data yet."""
    existing = set(db.scalars(select(Fundamental.symbol)))
    missing = [symbol for symbol in SYMBOLS if symbol not in existing]
    if not missing or not SNAPSHOT_PATH.exists():
        return 0
    snapshot = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    rows = [_snapshot_row(symbol, snapshot[symbol]) for symbol in missing if symbol in snapshot]
    db.add_all(rows)
    db.commit()
    return len(rows)


def save_company(db, symbol: str, figures: dict, ratios: dict | None) -> None:
    """Store a successful live fetch.

    If the ratio provider failed, the previous ratios and their own timestamp are
    kept instead of being blanked.
    """
    now = utcnow()
    row = db.get(Fundamental, symbol)
    if row is None:
        row = Fundamental(symbol=symbol)
        db.add(row)
    for key, value in figures.items():
        if key in {"sector", "industry", "summary"} and not value:
            continue  # descriptive text rarely changes; keep what we have
        setattr(row, key, value)
    row.source = "live"
    row.fetched_at = now
    if ratios is not None:
        row.roce = ratios["roce"]
        row.dividend_yield = ratios["dividend_yield"]
        row.ratios_basis = ratios["ratios_basis"]
        row.ratios_fetched_at = now
    db.commit()


def iso_utc(value: datetime | None) -> str | None:
    return None if value is None else value.replace(tzinfo=timezone.utc).isoformat()


def _as_dict(row: Fundamental, now: datetime) -> dict:
    record = {key: getattr(row, key) for key in METRIC_KEYS}
    oldest = min(filter(None, (row.fetched_at, row.ratios_fetched_at)))
    record.update(
        symbol=row.symbol,
        name=row.name,
        sector=row.sector,
        industry=row.industry,
        summary=row.summary or "",
        source=row.source,
        fetched_at=iso_utc(row.fetched_at),
        ratios_fetched_at=iso_utc(row.ratios_fetched_at),
        ratios_basis=row.ratios_basis,
        stale=row.source == "snapshot" or now - oldest > STALE_AFTER,
    )
    return record


def load_companies(db) -> list[dict]:
    now = utcnow()
    rows = db.scalars(select(Fundamental).order_by(Fundamental.symbol))
    return [_as_dict(row, now) for row in rows if row.symbol in SYMBOL_SET]


def data_version(db) -> str:
    """Changes whenever a job publishes new data, which invalidates cached answers."""
    latest = db.scalar(select(func.max(JobRun.finished_at)).where(JobRun.status == "success"))
    return latest.isoformat() if latest else "seed"
