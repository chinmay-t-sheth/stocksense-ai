import pytest
from classifier import classify_query
from evaluator import score_confidence
from cache import RedisCache

# --- Classifier tests ---

def test_single_stock_classification():
    result = classify_query("Tell me about Reliance Industries")
    assert result["query_type"] == "single_stock"
    assert "RELIANCE" in result["entities"]

def test_comparison_classification():
    result = classify_query("Compare TCS and Infosys")
    assert result["query_type"] == "comparison"

def test_sector_classification():
    result = classify_query("How is the banking sector performing?")
    assert result["query_type"] == "sector"

def test_trend_classification():
    result = classify_query("Which stocks have momentum right now?")
    assert result["query_type"] == "ranking"

def test_hdfc_icici_comparison():
    result = classify_query("Is HDFC better than ICICI?")
    assert result["query_type"] == "comparison"
    assert result["entities"] == ["HDFCBANK", "ICICIBANK"]

# --- Evaluator tests ---

def test_high_confidence_answer():
    chunks = [
        "TCS valuation: PE ratio 15.37, ROE 0.48, Debt to equity 10.38.",
        "TCS growth metrics: Revenue growth 0.096.",
    ]
    answer = (
        "Based on the data, TCS shows strong fundamentals. "
        "The current PE ratio is 15.37 and ROE indicates 48% return on equity. "
        "Revenue growth of 9.6% shows consistent performance. "
        "According to Screener, ROCE stands at 63%."
    )
    result = score_confidence(answer, chunks)
    assert result["confidence_score"] > 0
    assert result["confidence_label"] in ["low", "medium", "high"]
    assert result["hallucination_hits"] == 0

def test_weak_answer_penalized():
    chunks = ["TCS valuation: PE ratio 15.37, ROE 0.48."]
    answer = "I think TCS is probably good. I'm not sure about valuation. Could be worth it."
    result = score_confidence(answer, chunks)
    assert result["hallucination_hits"] > 0
    assert result["confidence_score"] < 0.3

def test_empty_chunks():
    result = score_confidence("Some answer", [])
    assert result["confidence_score"] >= 0

# --- Cache tests ---

def test_cache_miss():
    c = RedisCache(ttl_seconds=60, force_memory=True)
    result = c.get("test query", [])
    assert result is None

def test_cache_hit():
    c = RedisCache(ttl_seconds=60, force_memory=True)
    data = {"answer": "test", "query_type": "single_stock"}
    c.set("test query", [], data)
    result = c.get("test query", [])
    assert result == data

def test_cache_ttl_expiry():
    import time
    c = RedisCache(ttl_seconds=1, force_memory=True)
    data = {"answer": "test"}
    c.set("test query", [], data)
    time.sleep(2)
    result = c.get("test query", [])
    assert result is None

def test_cache_stats():
    c = RedisCache(ttl_seconds=60, force_memory=True)
    c.get("q1", [])
    c.set("q1", [], {"answer": "x"})
    c.get("q1", [])
    stats = c.stats()
    assert stats["hits"] == 1
    assert stats["misses"] == 1
    assert stats["hit_rate"] == 0.5

def test_cache_clear():
    c = RedisCache(ttl_seconds=60, force_memory=True)
    c.set("q1", [], {"answer": "x"})
    c.clear()
    assert c.get("q1", []) is None
    assert c.stats()["size"] == 0

def test_different_queries_different_keys():
    c = RedisCache(ttl_seconds=60, force_memory=True)
    c.set("query A", [], {"answer": "A"})
    result = c.get("query B", [])
    assert result is None
