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
