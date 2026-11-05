import os
os.environ["TOKENIZERS_PARALLELISM"] = "false"

import yfinance as yf
import requests
from bs4 import BeautifulSoup
import json
import re
import asyncio
import httpx
from datetime import datetime, timedelta, timezone


def with_provenance(data: dict, source: str, stale: bool = False,
                    fetched_at: datetime = None) -> dict:
    """Attach uniform source and freshness metadata without mutating input."""
    timestamp = fetched_at or datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return {
        **data,
        "source": source,
        "stale": stale,
        "fetched_at": timestamp.astimezone(timezone.utc).isoformat(),
    }

def _load_snapshot() -> dict:
    """Load pre-built snapshot if available (used in cloud deployment)."""
    snapshot_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stock_data_snapshot.json")
    if os.path.exists(snapshot_path):
        with open(snapshot_path, "r") as f:
            return json.load(f)
    return {}

_SNAPSHOT = _load_snapshot()


def get_snapshot_data(symbol: str, reason: str = "live data unavailable") -> dict | None:
    record = _SNAPSHOT.get(symbol)
    if record is None:
        return None
    result = with_provenance(record, source="snapshot", stale=True)
    result["fallback_reason"] = reason
    return result
STOCKS = [
    # Large cap — Nifty 50 core
    "RELIANCE", "TCS", "INFY", "HDFCBANK", "ICICIBANK",
    "WIPRO", "AXISBANK", "SBIN", "BAJFINANCE", "MARUTI",
    "TITAN", "NESTLEIND", "HINDUNILVR", "ITC", "LT",
    "SUNPHARMA", "DRREDDY", "BAJAJFINSV", "COALINDIA", "ONGC",

    # IT & Tech
    "HCLTECH", "TECHM", "MPHASIS", "PERSISTENT", "COFORGE",

    # Banking & Finance
    "KOTAKBANK", "INDUSINDBK", "FEDERALBNK", "BANDHANBNK", "PNB",

    # Pharma & Healthcare
    "CIPLA", "DIVISLAB", "APOLLOHOSP", "MANKIND", "LAURUSLABS",

    # Auto
    "HEROMOTOCO", "BAJAJ-AUTO", "EICHERMOT", "TVSMOTOR", "ASHOKLEY",

    # FMCG & Consumer
    "DABUR", "MARICO", "BRITANNIA", "COLPAL", "EMAMILTD",

    # Infra & Energy
    "ADANIPORTS", "NTPC", "POWERGRID", "BPCL", "GAIL",
]

def clean(value: str) -> str:
    if not value:
        return ""
    value = re.sub(r'[\n\r\t]', ' ', value)
    value = re.sub(r'\s+', ' ', value)
    value = value.replace('₹', '').replace('\u20b9', '').strip()
    return value

def get_yfinance_data(symbol: str) -> dict:
    try:
        ticker = yf.Ticker(f"{symbol}.NS")
        info = ticker.info
        return with_provenance({
            "symbol": symbol,
            "name": info.get("longName", ""),
            "sector": info.get("sector", ""),
            "industry": info.get("industry", ""),
            "current_price": info.get("currentPrice"),
            "market_cap": info.get("marketCap"),
            "pe_ratio": info.get("trailingPE"),
            "pb_ratio": info.get("priceToBook"),
            "roe": info.get("returnOnEquity"),
            "revenue_growth": info.get("revenueGrowth"),
            "debt_to_equity": info.get("debtToEquity"),
            "52w_high": info.get("fiftyTwoWeekHigh"),
            "52w_low": info.get("fiftyTwoWeekLow"),
            "summary": info.get("longBusinessSummary", "")[:500]
        }, source="yfinance", stale=False)
    except Exception as e:
        return {"symbol": symbol, "error": str(e)}

async def get_screener_data_async(symbol: str, client: httpx.AsyncClient) -> dict:
    url = f"https://www.screener.in/company/{symbol}/consolidated/"
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        res = await client.get(url, headers=headers, timeout=10)
        res.raise_for_status()
        soup = BeautifulSoup(res.text, "html.parser")
        ratios = {}
        for li in soup.select("#top-ratios li"):
            name = li.select_one(".name")
            value = li.select_one(".value, .number")
            if name and value:
                ratios[clean(name.text)] = clean(value.text)
        return {"screener_ratios": ratios}
    except Exception as e:
        return {"screener_ratios": {}, "screener_error": str(e)}

async def get_stock_data_async(symbol: str, client: httpx.AsyncClient) -> dict:
    """Async version — fetches yfinance in thread + screener async."""
    loop = asyncio.get_event_loop()
    yf_data = await loop.run_in_executor(None, get_yfinance_data, symbol)
    screener_data = await get_screener_data_async(symbol, client)
    return {**yf_data, **screener_data}

async def fetch_multiple_async(symbols: list[str]) -> dict:
    """Fetch all symbols in parallel — core performance upgrade."""
    limits = httpx.Limits(max_connections=10, max_keepalive_connections=5)
    async with httpx.AsyncClient(limits=limits, timeout=15, follow_redirects=True) as client:
        tasks = [get_stock_data_async(sym, client) for sym in symbols]
        results = await asyncio.gather(*tasks, return_exceptions=True)
    output = {}
    for sym, result in zip(symbols, results):
        if isinstance(result, Exception):
            output[sym] = {"symbol": sym, "error": str(result)}
        else:
            output[sym] = result
    return output

def get_stock_data(symbol: str) -> dict:
    """Sync wrapper — checks Postgres cache, then snapshot, then live fetch."""
    db = None
    try:
        from database import SessionLocal, StockCache
        db = SessionLocal()
        cached = db.query(StockCache).filter(
            StockCache.symbol == symbol,
            StockCache.expires_at > datetime.now()
        ).first()
        if cached:
            print(f"[data] cache hit for {symbol}")
            result = dict(cached.data or {})
            result.setdefault("source", "postgres_cache")
            result.setdefault("stale", False)
            result.setdefault(
                "fetched_at",
                cached.fetched_at.replace(tzinfo=timezone.utc).isoformat()
                if cached.fetched_at else datetime.now(timezone.utc).isoformat(),
            )
            result["cached"] = True
            return result
    except Exception:
        pass
    finally:
        if db is not None:
            try:
                db.close()
            except Exception:
                pass

    # Prefer live data. The bundled snapshot is only a labelled stale fallback.
    try:
        result = asyncio.run(fetch_multiple_async([symbol]))[symbol]
        if result.get("error") or result.get("current_price") is None:
            raise RuntimeError(result.get("error") or "live response has no current price")
        db = None
        try:
            from database import SessionLocal, StockCache
            db = SessionLocal()
            existing = db.query(StockCache).filter(StockCache.symbol == symbol).first()
            if existing:
                existing.data = result
                existing.fetched_at = datetime.now()
                existing.expires_at = datetime.now() + timedelta(hours=1)
            else:
                db.add(StockCache(
                    symbol=symbol,
                    data=result,
                    fetched_at=datetime.now(),
                    expires_at=datetime.now() + timedelta(hours=1)
                ))
            db.commit()
        except Exception:
            if db is not None:
                try:
                    db.rollback()
                except Exception:
                    pass
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass
        return result
    except Exception as e:
        print(f"[data] live fetch failed: {e}")
        if symbol in _SNAPSHOT:
            print(f"[data] stale snapshot fallback for {symbol}")
            return get_snapshot_data(symbol, str(e))
        return {"symbol": symbol, "error": str(e)}

if __name__ == "__main__":
    import time

    print("Sequential (old way):")
    t = time.time()
    for sym in ["RELIANCE", "TCS", "INFY"]:
        get_stock_data(sym)
        print(f"  {sym} done")
    print(f"  Total: {time.time()-t:.1f}s\n")

    print("Parallel (new way):")
    t = time.time()
    results = asyncio.run(fetch_multiple_async(["RELIANCE", "TCS", "INFY"]))
    for sym in results:
        print(f"  {sym} done")
    print(f"  Total: {time.time()-t:.1f}s")
