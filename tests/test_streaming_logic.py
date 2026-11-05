from types import SimpleNamespace

import agent
from agent import stream_llm


class FakeCompletions:
    def create(self, **kwargs):
        assert kwargs["stream"] is True
        for text in ["real ", "stream"]:
            yield SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content=text))]
            )


def test_stream_llm_forwards_provider_deltas():
    client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    assert list(stream_llm([{"role": "user", "content": "hi"}], client=client)) == ["real ", "stream"]


def test_answerer_appends_history(monkeypatch):
    answer = "A sufficiently complete grounded answer for this regression test."
    response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=answer))])
    completions = SimpleNamespace(create=lambda **kwargs: response)
    fake = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    monkeypatch.setattr(agent, "client", fake)
    state = {
        "query": "TCS", "query_type": "single_stock", "entities": ["TCS"],
        "fetched_data": {}, "retrieved_chunks": ["TCS data"],
        "answer": "", "evaluation": {},
        "history": [{"query": "old", "answer": "old answer"}],
    }
    result = agent.answerer_node(state)
    assert result["history"][-1] == {"query": "TCS", "answer": answer}


def test_ranking_fetch_closes_database_session_when_read_fails(monkeypatch):
    import database
    import ranker

    class FakeDB:
        closed = False

        def close(self):
            self.closed = True

    db = FakeDB()
    monkeypatch.setattr(database, "SessionLocal", lambda: db)
    monkeypatch.setattr(
        ranker,
        "get_rankings_from_db",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("database read failed")),
    )
    monkeypatch.setattr(ranker, "get_top_stocks", lambda **_kwargs: [])

    result = agent.fetcher_node({
        "query": "best stocks", "query_type": "ranking", "entities": [],
        "fetched_data": {}, "retrieved_chunks": [], "answer": "",
        "evaluation": {}, "history": [],
    })

    assert result["fetched_data"]["rankings"] == []
    assert db.closed


def test_ranking_prompt_includes_as_of_date_and_staleness():
    messages = agent.build_messages({
        "query": "best stocks", "query_type": "ranking", "entities": [],
        "fetched_data": {"rankings": [{
            "rank": 1, "symbol": "TCS", "combined_score": 90,
            "mag_norm": 80, "trend_norm": 100, "mag_bias": "UPWARD",
            "trend_direction": "UP", "avg_r2": 0.8, "avg_ha_score": 0.7,
            "as_of": "2026-11-04", "stale": True,
        }]},
        "retrieved_chunks": [], "answer": "", "evaluation": {}, "history": [],
    })

    context = messages[-1]["content"]
    assert "2026-11-04" in context
    assert "stale" in context.casefold()


def test_follow_up_resolves_last_mentioned_stock(monkeypatch):
    observed = {}
    def fake_retrieve(query, n_results):
        observed["query"] = query
        return []

    monkeypatch.setattr(agent, "retrieve", fake_retrieve)
    state = {
        "query": "What about its PE?", "query_type": "unknown", "entities": [],
        "fetched_data": {}, "retrieved_chunks": [], "answer": "",
        "evaluation": {}, "history": [{"query": "Compare TCS and INFY", "answer": "..."}],
    }

    agent.retriever_node(state)

    assert observed["query"].startswith("INFY ")


def test_follow_up_does_not_infer_stock_from_ticker_substring(monkeypatch):
    observed = {}
    def fake_retrieve(query, n_results):
        observed["query"] = query
        return []

    monkeypatch.setattr(agent, "retrieve", fake_retrieve)
    state = {
        "query": "What about its PE?", "query_type": "unknown", "entities": [],
        "fetched_data": {}, "retrieved_chunks": [], "answer": "",
        "evaluation": {}, "history": [{"query": "The result seems strong", "answer": "..."}],
    }

    agent.retriever_node(state)

    assert observed["query"] == "What about its PE?"


def test_non_stream_evaluator_receives_fetched_stock_data(monkeypatch):
    captured = {}
    answer = "A sufficiently complete answer grounded in fetched stock data."
    response = SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content=answer), finish_reason="stop"
    )])
    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **_kwargs: response
    )))
    monkeypatch.setattr(agent, "get_groq_client", lambda: fake_client)
    monkeypatch.setattr(agent, "score_confidence", lambda _answer, context: captured.update(context=context) or {
        "confidence_label": "medium", "confidence_score": 0.5,
    })
    state = {
        "query": "TCS price", "query_type": "single_stock", "entities": ["TCS"],
        "fetched_data": {"TCS": {"current_price": 100, "source": "yfinance"}},
        "retrieved_chunks": [], "answer": "", "evaluation": {}, "history": [],
    }

    agent.answerer_node(state)

    assert any("current_price" in str(item) for item in captured["context"])


def test_stream_evaluator_receives_fetched_stock_data(monkeypatch):
    captured = {}
    monkeypatch.setattr(agent, "planner_node", lambda value: value)
    monkeypatch.setattr(agent, "fetcher_node", lambda value: {
        **value, "fetched_data": {"TCS": {"current_price": 100, "source": "yfinance"}}
    })
    monkeypatch.setattr(agent, "retriever_node", lambda value: value)
    monkeypatch.setattr(agent, "stream_llm", lambda _messages: iter(["A sufficiently complete answer grounded in fetched data."]))
    monkeypatch.setattr(agent, "score_confidence", lambda _answer, context: captured.update(context=context) or {
        "confidence_label": "medium", "confidence_score": 0.5,
    })

    list(agent.stream_query_events("TCS price", []))

    assert any("current_price" in str(item) for item in captured["context"])
