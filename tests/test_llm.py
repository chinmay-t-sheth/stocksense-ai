import asyncio
import json
from types import SimpleNamespace

import groq
import httpx
import pytest

from llm import LanguageModel, LLMError, facts_text, plan_schema, planner_prompt, planner_question
from query import QueryPlan, execute

VALID = {"intent": "screen", "sort_by": "roe", "limit": 3}


def reply(content):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


def chunk(text=None, finish=None):
    return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text),
                                                    finish_reason=finish)])


class Client:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        if kwargs.get("stream"):
            async def stream():
                for item in outcome:
                    yield item
            return stream()
        return outcome


def rate_limit():
    response = httpx.Response(429, headers={"retry-after": "7.2"},
                              request=httpx.Request("POST", "https://example.test"))
    return groq.RateLimitError("slow down", response=response, body=None)


def run_plan(client, companies):
    return asyncio.run(LanguageModel("", "openai/gpt-oss-20b", client).plan("q", [], companies))


def collect(client):
    async def go():
        return [p async for p in LanguageModel("", "m", client).write("q", "facts")]
    return asyncio.run(go())


def test_schema_is_strict_and_limited_to_covered_values(companies):
    schema = plan_schema(companies)

    def check(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for value in node.values():
                check(value)
        elif isinstance(node, list):
            for value in node:
                check(value)

    check(schema)
    assert set(schema["properties"]) == set(QueryPlan.model_fields)
    assert len(schema["properties"]["symbols"]["items"]["enum"]) == 50


def test_prompt_stays_small_enough_for_the_provider_limit(companies):
    assert len(planner_prompt(companies)) < 5000


def test_history_carries_questions_and_symbols_only():
    text = planner_question("its PE?", [{"question": "TCS?", "symbols": ["TCS"]}])
    assert "TCS?" in text and "companies shown: TCS" in text and text.endswith("its PE?")


def test_writer_is_not_asked_to_discuss_advice(companies):
    result = execute(QueryPlan(intent="companies", symbols=["TCS"], advice_requested=True),
                     companies)
    assert result.disclaimer and result.disclaimer not in facts_text(result)


def test_valid_plan_is_parsed_with_strict_output(companies):
    client = Client(reply(json.dumps(VALID)))
    assert run_plan(client, companies).sort_by == "roe"
    assert client.calls[0]["response_format"]["json_schema"]["strict"] is True
    assert client.calls[0]["reasoning_effort"] == "low"


def test_invalid_plan_is_retried_once(companies):
    client = Client(reply("not json"), reply(json.dumps(VALID)))
    assert run_plan(client, companies).intent == "screen" and len(client.calls) == 2
    with pytest.raises(LLMError) as error:
        run_plan(Client(reply("x"), reply('{"intent": "nope"}')), companies)
    assert error.value.code == "bad_plan"


def rejected(generation):
    response = httpx.Response(400, request=httpx.Request("POST", "https://example.test"))
    body = {"error": {"message": "Generated JSON does not match the expected schema.",
                      "code": "json_validate_failed", "failed_generation": generation}}
    return groq.BadRequestError("rejected", response=response, body=body)


def test_every_field_the_prompt_leaves_empty_accepts_that_value(companies):
    """The live model sends null for ranking_score on non-ranking questions."""
    properties = plan_schema(companies)["properties"]
    for name in ("sort_by", "bias", "ranking_score"):
        assert {"type": "null"} in properties[name]["anyOf"], name
        assert name in planner_prompt(companies).split("set unused")[1]
    assert QueryPlan.model_validate({**VALID, "ranking_score": None}).ranking_score is None


def test_rejected_plan_with_null_fields_is_repaired_without_a_second_call(companies):
    generation = json.dumps({**VALID, "order": None, "message": None})
    client = Client(rejected(generation))
    assert run_plan(client, companies).sort_by == "roe" and len(client.calls) == 1


def test_repair_reports_unknown_companies_and_never_widens_the_search(companies):
    generation = json.dumps({"intent": "screen", "symbols": ["TCS", "HDFC Life"],
                             "industries": ["Insurance"]})
    plan = run_plan(Client(rejected(generation)), companies)
    assert plan.symbols == ["TCS"] and plan.unsupported_companies == ["HDFC Life"]
    assert plan.industries == [] and plan.keywords == ["Insurance"]


def test_unrepairable_plan_is_retried_with_the_reason(companies):
    client = Client(rejected("{broken"), reply(json.dumps(VALID)))
    assert run_plan(client, companies).intent == "screen"
    assert "rejected" in client.calls[1]["messages"][-1]["content"]


def test_rate_limit_is_reported_at_once_with_the_wait(companies):
    client = Client(rate_limit())
    with pytest.raises(LLMError) as error:
        run_plan(client, companies)
    assert error.value.code == "rate_limited" and error.value.retry_after == 8
    assert len(client.calls) == 1


def test_connection_failure_is_retried_then_reported(companies):
    failure = groq.APIConnectionError(request=httpx.Request("POST", "https://example.test"))
    with pytest.raises(LLMError) as error:
        run_plan(Client(failure, failure), companies)
    assert error.value.code == "unavailable"


def test_missing_key():
    with pytest.raises(LLMError) as error:
        asyncio.run(LanguageModel("", "m").plan("q", [], []))
    assert error.value.code == "misconfigured"


def test_complete_stream():
    assert collect(Client([chunk("Hello "), chunk("world"), chunk(finish="stop")])) == ["Hello ", "world"]


@pytest.mark.parametrize("ending", [[chunk(finish="length")], []])
def test_cut_off_stream_is_an_error(ending):
    with pytest.raises(LLMError) as error:
        collect(Client([chunk("Hel"), *ending]))
    assert error.value.code == "incomplete"


def test_writer_sees_the_table_and_notes(companies):
    result = execute(QueryPlan(intent="screen", sort_by="roe", limit=40), companies)
    facts = facts_text(result)
    assert "COLPAL" in facts and "ROE: 81.59%" in facts
    assert "first 12 of 40" in facts and "snapshot" in facts.lower()
    assert len(facts) < 5000
