import re
from pathlib import Path

import numpy as np

from auth import hash_password, verify_password
from cache import RedisCache
from classifier import classify_query
from ranker import normalize_0_100, percentile_rank


ROOT = Path(__file__).resolve().parents[1]


def test_aliases_are_canonical_supported_symbols():
    result = classify_query("Compare HDFC and ICICI")
    assert result["entities"] == ["HDFCBANK", "ICICIBANK"]


def test_entity_matching_deduplicates_aliases():
    result = classify_query("Compare Infosys INFY with Nestle NESTLEIND")
    assert result["entities"] == ["INFY", "NESTLEIND"]


def test_unknown_query_is_not_forced_to_single_stock():
    assert classify_query("explain duration risk")["query_type"] == "unknown"


def test_market_cap_question_about_a_stock_is_not_misclassified_as_market_trend():
    result = classify_query("What is TCS market cap?")
    assert result["query_type"] == "single_stock"
    assert result["entities"] == ["TCS"]


def test_cache_key_uses_every_history_turn_used_by_agent():
    cache = RedisCache(ttl_seconds=60, force_memory=True)
    history_a = [
        {"query": "TCS", "answer": "a"},
        {"query": "follow up", "answer": "b"},
        {"query": "more", "answer": "c"},
    ]
    history_b = [
        {"query": "INFY", "answer": "a"},
        {"query": "follow up", "answer": "b"},
        {"query": "more", "answer": "c"},
    ]
    cache.set("is it expensive?", history_a, {"answer": "TCS"})
    assert cache.get("is it expensive?", history_b) is None


def test_cache_key_includes_older_history_used_for_entity_resolution():
    cache = RedisCache(ttl_seconds=60, force_memory=True)
    shared_recent_history = [
        {"query": "general question 1", "answer": "a"},
        {"query": "general question 2", "answer": "b"},
        {"query": "general question 3", "answer": "c"},
        {"query": "general question 4", "answer": "d"},
    ]
    history_a = [{"query": "Tell me about TCS", "answer": "TCS answer"}, *shared_recent_history]
    history_b = [{"query": "Tell me about INFY", "answer": "INFY answer"}, *shared_recent_history]

    cache.set("what is its PE?", history_a, {"answer": "TCS PE"})

    assert cache.get("what is its PE?", history_b) is None


def test_password_hash_is_salted_and_not_plain_sha256():
    first = hash_password("correct horse battery staple")
    second = hash_password("correct horse battery staple")
    assert first != second
    assert first.startswith("$2")
    assert verify_password("correct horse battery staple", first)
    assert not verify_password("wrong", first)


def test_percentile_ties_receive_same_rank():
    assert percentile_rank([1.0, 2.0, 2.0, 3.0]) == [0.0, 50.0, 50.0, 100.0]


def test_normalization_handles_missing_values():
    result = normalize_0_100([1.0, None, np.nan, 3.0])
    assert result == [0.0, None, None, 100.0]


def test_docker_context_excludes_secrets_and_local_state():
    patterns = (ROOT / ".dockerignore").read_text().splitlines()
    for required in [".env", ".git", "venv", "__pycache__", "chroma_db"]:
        assert required in patterns


def test_frontend_does_not_render_user_input_with_inner_html():
    html = (ROOT / "frontend" / "index.html").read_text()
    append = re.search(r"function appendMsg\(role, text\).*?\n\s*}", html, re.S)
    assert append
    assert "innerHTML" not in append.group(0)


def test_frontend_does_not_claim_all_market_data_is_live():
    html = (ROOT / "frontend" / "index.html").read_text()
    assert "Live NSE Data" not in html
    assert "any NSE stock" not in html
    assert "anything about NSE-listed stocks" not in html


def test_frontend_caps_sent_history_to_api_limit():
    html = (ROOT / "frontend" / "index.html").read_text()
    assert "history: history.slice(-8)" in html
