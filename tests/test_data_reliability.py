from datetime import datetime, timezone

from data import with_provenance
import data
import rag
from rag import chunk_stock, lexical_snapshot_retrieve


def test_data_provenance_is_explicit():
    result = with_provenance({"symbol": "TCS"}, source="snapshot", stale=True)
    assert result["source"] == "snapshot"
    assert result["stale"] is True
    datetime.fromisoformat(result["fetched_at"]).astimezone(timezone.utc)


def test_live_data_is_preferred_over_snapshot(monkeypatch):
    async def live(symbols):
        return {symbols[0]: with_provenance({"symbol": symbols[0], "current_price": 100}, "yfinance")}

    class BrokenSession:
        def __call__(self):
            raise RuntimeError("database down")

    import database
    monkeypatch.setattr(database, "SessionLocal", BrokenSession())
    monkeypatch.setattr(data, "fetch_multiple_async", live)
    monkeypatch.setitem(data._SNAPSHOT, "TCS", {"symbol": "TCS", "current_price": 1})
    result = data.get_stock_data("TCS")
    assert result["source"] == "yfinance"
    assert result["current_price"] == 100


def test_partial_provider_record_can_still_be_indexed():
    chunks = chunk_stock({"symbol": "TCS", "source": "snapshot", "stale": True})
    assert chunks
    assert all("TCS" in chunk["text"] for chunk in chunks)


def test_retrieval_has_native_dependency_free_fallback():
    results = lexical_snapshot_retrieve("TCS valuation ROE", n_results=3)
    assert results
    assert any("TCS" in text for text in results)


def test_retrieval_status_reports_fallback(monkeypatch):
    monkeypatch.setattr(rag, "_native_retrieval_available", False)
    assert rag.retrieval_backend_status() == "lexical-fallback"
