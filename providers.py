"""Calls to external market-data providers. No database access here."""

import logging
import math
import re

import httpx
import yfinance as yf
from bs4 import BeautifulSoup

logger = logging.getLogger("stocksense.providers")

# A Screener page is trusted when its P/E is this close to Yahoo's.
PE_AGREEMENT = 0.25
SUMMARY_LIMIT = 1500


class ProviderError(RuntimeError):
    pass


def to_number(value) -> float | None:
    """Parse numbers and strings such as '₹ 9,39,862 Cr.' or '63.0 %'."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        match = re.search(r"-?\d[\d,]*(?:\.\d+)?", value)
        if not match:
            return None
        value = match.group().replace(",", "")
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _scaled(value, factor: float) -> float | None:
    number = to_number(value)
    return None if number is None else number * factor


def trim_summary(text: str | None) -> str:
    """Cut long descriptions at a sentence end."""
    text = (text or "").strip()
    if len(text) <= SUMMARY_LIMIT:
        return text
    cut = text[:SUMMARY_LIMIT]
    end = cut.rfind(". ")
    return cut[: end + 1] if end > 0 else cut


def normalize_yahoo(symbol: str, info: dict) -> dict:
    price = to_number(info.get("currentPrice"))
    if price is None or price <= 0:
        raise ProviderError(f"Yahoo returned no current price for {symbol}")
    return {
        "name": info.get("longName") or symbol,
        "sector": info.get("sector") or None,
        "industry": info.get("industry") or None,
        "summary": trim_summary(info.get("longBusinessSummary")),
        "price": price,
        "market_cap": _scaled(info.get("marketCap"), 1e-7),  # rupees to crore
        "pe": to_number(info.get("trailingPE")),
        "pb": to_number(info.get("priceToBook")),
        "roe": _scaled(info.get("returnOnEquity"), 100),  # fraction to percent
        "revenue_growth": _scaled(info.get("revenueGrowth"), 100),
        # Yahoo reports a percentage; 36.6 means 0.366 times.
        "debt_to_equity": _scaled(info.get("debtToEquity"), 0.01),
        "week52_high": to_number(info.get("fiftyTwoWeekHigh")),
        "week52_low": to_number(info.get("fiftyTwoWeekLow")),
    }


def fetch_yahoo(symbol: str) -> dict:
    try:
        info = yf.Ticker(f"{symbol}.NS").info
    except Exception as exc:
        raise ProviderError(f"Yahoo request failed for {symbol}: {exc}") from exc
    return normalize_yahoo(symbol, info or {})


def parse_screener(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    ratios = {}
    for item in soup.select("#top-ratios li"):
        name = item.select_one(".name")
        value = item.select_one(".value")
        if name and value:
            ratios[name.get_text(strip=True)] = value.get_text(" ", strip=True)
    return {
        "pe": to_number(ratios.get("Stock P/E")),
        "roce": to_number(ratios.get("ROCE")),
        "dividend_yield": to_number(ratios.get("Dividend Yield")),
    }


def _disagreement(page: dict, yahoo_pe: float | None) -> float:
    if yahoo_pe is None or yahoo_pe <= 0 or page["pe"] is None:
        return math.inf
    return abs(page["pe"] - yahoo_pe) / yahoo_pe


def fetch_screener(symbol: str, client: httpx.Client, yahoo_pe: float | None) -> dict | None:
    """Return ROCE and dividend yield, or None when Screener is unavailable.

    The consolidated page is outdated for some companies, so when its P/E does
    not agree with Yahoo's, the standalone page is also read and the closer one
    is used.
    """
    pages: list[tuple[str, dict]] = []
    for basis, suffix in (("consolidated", "consolidated/"), ("standalone", "")):
        try:
            response = client.get(f"https://www.screener.in/company/{symbol}/{suffix}")
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("Screener %s page failed for %s: %s", basis, symbol, exc)
            continue
        page = parse_screener(response.text)
        if page["roce"] is None and page["dividend_yield"] is None:
            continue
        pages.append((basis, page))
        if page["roce"] is not None and (
                yahoo_pe is None or _disagreement(page, yahoo_pe) <= PE_AGREEMENT):
            break
    if not pages:
        return None
    basis, page = min(pages, key=lambda item: (item[1]["roce"] is None,
                                               _disagreement(item[1], yahoo_pe)))
    return {"roce": page["roce"], "dividend_yield": page["dividend_yield"], "ratios_basis": basis}
