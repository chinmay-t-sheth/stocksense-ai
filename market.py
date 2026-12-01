"""Daily price history for charts, cached to avoid repeating provider calls."""

import logging

import yfinance as yf

from cache import TTLCache

logger = logging.getLogger("stocksense.market")
history_cache = TTLCache(ttl_seconds=900, max_entries=250)
PERIODS = ("1mo", "3mo", "6mo", "1y")


class MarketDataError(RuntimeError):
    pass


def price_history(symbol: str, period: str) -> dict:
    cached = history_cache.get((symbol, period))
    if cached:
        return cached
    try:
        frame = yf.Ticker(f"{symbol}.NS").history(period=period, timeout=15)
        frame = frame.dropna(subset=["Close"]) if not frame.empty else frame
    except Exception as exc:
        logger.warning("Price history failed for %s: %s", symbol, exc)
        raise MarketDataError("Price history is unavailable right now.") from exc
    if frame.empty:
        raise MarketDataError("The data provider returned no price history.")
    result = {
        "symbol": symbol,
        "period": period,
        "source": "Yahoo Finance",
        "dates": frame.index.strftime("%Y-%m-%d").tolist(),
        "close": [round(float(value), 2) for value in frame["Close"]],
    }
    history_cache.set((symbol, period), result)
    return result
