import httpx
import pytest

import providers
from database import Fundamental
from providers import ProviderError, fetch_screener, normalize_yahoo, to_number, trim_summary
from store import SNAPSHOT_CAPTURED_AT, load_companies, save_company, seed_from_snapshot
from universe import SYMBOLS


def page(pe, roce):
    items = "".join(
        f'<li><span class="name">{name}</span><span class="value">{value}</span></li>'
        for name, value in [("Stock P/E", pe), ("ROCE", f"{roce} %"), ("Dividend Yield", "2.64 %")])
    return f'<ul id="top-ratios">{items}</ul>'


def screener_client(consolidated, standalone):
    def handler(request):
        body = consolidated if "consolidated" in request.url.path else standalone
        return httpx.Response(404) if body is None else httpx.Response(200, text=body)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_outdated_consolidated_page_is_rejected():
    client = screener_client(page(115, 179), page(35.8, 108))
    result = fetch_screener("COLPAL", client, yahoo_pe=36.5)
    assert result == {"roce": 108.0, "dividend_yield": 2.64, "ratios_basis": "standalone"}


def test_agreeing_consolidated_page_is_preferred():
    client = screener_client(page(17.2, 63), page(16.9, 76))
    assert fetch_screener("TCS", client, yahoo_pe=18.2)["ratios_basis"] == "consolidated"


def test_screener_outage_returns_none():
    assert fetch_screener("TCS", screener_client(None, None), yahoo_pe=18) is None


def test_yahoo_units_are_normalised():
    record = normalize_yahoo("TCS", {"currentPrice": 100, "marketCap": 5e11, "returnOnEquity": 0.45,
                                     "revenueGrowth": -0.02, "trailingPE": float("nan")})
    assert record["market_cap"] == pytest.approx(50000)
    assert record["roe"] == pytest.approx(45) and record["revenue_growth"] == pytest.approx(-2)
    assert record["pe"] is None and record["summary"] == ""


def test_yahoo_record_without_price_is_an_error():
    with pytest.raises(ProviderError):
        normalize_yahoo("TCS", {"longName": "x"})


def test_number_parsing():
    assert to_number("₹ 9,39,862 Cr.") == 939862
    assert to_number("-3.5 %") == -3.5
    assert to_number("") is None and to_number(True) is None


def test_summary_is_cut_at_a_sentence():
    text = "A sentence. " * 300
    assert trim_summary(text).endswith(".") and len(trim_summary(text)) <= providers.SUMMARY_LIMIT


def test_seed_is_labelled_with_the_real_capture_date_and_runs_once(db):
    assert seed_from_snapshot(db) == len(SYMBOLS)
    assert seed_from_snapshot(db) == 0
    record = load_companies(db)[0]
    assert record["source"] == "snapshot" and record["stale"] is True
    assert record["fetched_at"].startswith(SNAPSHOT_CAPTURED_AT.date().isoformat())


def live_figures():
    return normalize_yahoo("TCS", {"currentPrice": 2600, "longName": "Tata Consultancy Services",
                                   "sector": "Technology", "returnOnEquity": 0.4})


def test_live_data_replaces_the_snapshot(db):
    seed_from_snapshot(db)
    save_company(db, "TCS", live_figures(),
                 {"roce": 60.0, "dividend_yield": 2.0, "ratios_basis": "standalone"})
    record = next(c for c in load_companies(db) if c["symbol"] == "TCS")
    assert record["source"] == "live" and record["stale"] is False
    assert record["price"] == 2600 and record["roce"] == 60.0
    assert record["summary"], "an empty provider description must not erase the stored one"


def test_ratio_failure_keeps_old_ratios_and_flags_them(db):
    seed_from_snapshot(db)
    before = db.get(Fundamental, "TCS").roce
    save_company(db, "TCS", live_figures(), None)
    record = next(c for c in load_companies(db) if c["symbol"] == "TCS")
    assert record["roce"] == before and record["stale"] is True
    assert record["ratios_fetched_at"].startswith("2026-07-06")
