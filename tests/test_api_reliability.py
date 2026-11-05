import json

import auth
import main
from fastapi.testclient import TestClient


client = TestClient(main.app)


def _result(answer="ok"):
    return {
        "answer": answer,
        "query_type": "single_stock",
        "evaluation": {"confidence_label": "medium", "confidence_score": 0.5},
        "history": [{"query": "TCS", "answer": answer}],
    }


def test_health_reports_configured_not_indexed():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["stocks_configured"] == 50
    assert "stocks_indexed" not in response.json()


def test_unsupported_stock_is_404():
    response = client.get("/stocks/NOTREAL")
    assert response.status_code == 404


def test_invalid_history_period_is_422():
    response = client.get("/stocks/TCS/history?period=5y")
    assert response.status_code == 422


def test_admin_endpoint_is_protected():
    assert client.delete("/cache").status_code == 403


def test_invalid_optional_bearer_token_is_rejected(monkeypatch):
    def should_not_run(*args, **kwargs):
        raise AssertionError("query pipeline must not run for an invalid token")

    monkeypatch.setattr(main, "run_query", should_not_run)
    response = client.post(
        "/query",
        headers={"Authorization": "Bearer invalid-token"},
        json={"query": "TCS invalid authentication check", "history": []},
    )
    assert response.status_code == 401


def test_malformed_history_is_rejected():
    response = client.post("/query", json={"query": "TCS", "history": [{"query": "missing answer"}]})
    assert response.status_code == 422


def test_blank_history_fields_are_rejected():
    response = client.post(
        "/query",
        json={"query": "TCS", "history": [{"query": "   ", "answer": "   "}]},
    )
    assert response.status_code == 422


def test_blank_query_is_rejected():
    response = client.post("/query", json={"query": "   ", "history": []})
    assert response.status_code == 422


def test_blank_auth_usernames_are_rejected():
    register = client.post("/auth/register", json={"username": "   ", "password": "secret1"})
    short_register = client.post("/auth/register", json={"username": "  a ", "password": "secret1"})
    login = client.post("/auth/login", json={"username": "   ", "password": "secret1"})
    assert register.status_code == 422
    assert short_register.status_code == 422
    assert login.status_code == 422


def test_query_failure_is_not_returned_as_http_200(monkeypatch):
    def fail(*args, **kwargs):
        raise TimeoutError("model timeout")

    monkeypatch.setattr(main, "run_query", fail)
    response = client.post("/query", json={"query": "TCS", "history": []})
    assert response.status_code == 503
    assert response.json()["detail"] == "Query service unavailable"


def test_cached_query_is_still_logged(monkeypatch):
    class FakeDB:
        def __init__(self):
            self.added = []
            self.committed = False

        def add(self, entry):
            self.added.append(entry)

        def commit(self):
            self.committed = True

    fake_db = FakeDB()

    def override_db():
        yield fake_db

    main.app.dependency_overrides[main.get_db] = override_db
    try:
        payload = {"query": "TCS cached log", "history": []}
        main.cache.set(payload["query"], [], {
            "answer": "cached answer",
            "query_type": "single_stock",
            "confidence": {"confidence_label": "medium", "confidence_score": 0.5},
            "history": [],
        })
        response = client.post("/query", json=payload)
    finally:
        main.app.dependency_overrides.pop(main.get_db, None)

    assert response.status_code == 200
    assert len(fake_db.added) == 1
    assert fake_db.added[0].query == "TCS cached log"
    assert fake_db.committed


def test_cached_stream_query_is_still_logged(monkeypatch):
    class FakeDB:
        def __init__(self):
            self.added = []
            self.committed = False

        def add(self, entry):
            self.added.append(entry)

        def commit(self):
            self.committed = True

    fake_db = FakeDB()

    def override_db():
        yield fake_db

    main.app.dependency_overrides[main.get_db] = override_db
    try:
        payload = {"query": "TCS cached stream log", "history": []}
        main.cache.set(payload["query"], [], {
            "answer": "cached stream answer",
            "query_type": "single_stock",
            "confidence": {"confidence_label": "medium", "confidence_score": 0.5},
            "history": [],
        })
        response = client.post("/query/stream", json=payload)
    finally:
        main.app.dependency_overrides.pop(main.get_db, None)

    assert response.status_code == 200
    assert "cached stream answer" in response.text
    assert len(fake_db.added) == 1
    assert fake_db.added[0].query == payload["query"]
    assert fake_db.committed


def test_stream_endpoint_uses_query_cache(monkeypatch):
    main.cache.clear()
    calls = {"count": 0}

    def stream(*args, **kwargs):
        calls["count"] += 1
        yield {"type": "token", "text": "cached answer"}
        yield {"type": "done", "result": _result("cached answer")}

    monkeypatch.setattr(main, "stream_query_events", stream)
    payload = {"query": "TCS cache parity", "history": []}
    first = client.post("/query/stream", json=payload)
    second = client.post("/query/stream", json=payload)
    assert first.status_code == second.status_code == 200
    assert calls["count"] == 1
    assert "cached answer" in second.text
