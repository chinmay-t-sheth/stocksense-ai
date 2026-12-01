"""Tests use their own database and never call external services."""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Set before any application import, so a developer's .env can never be used.
_DIRECTORY = tempfile.mkdtemp(prefix="stocksense-tests-")
os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL") or f"sqlite:///{_DIRECTORY}/test.db"
os.environ["GROQ_API_KEY"] = ""
os.environ["GROQ_MODEL"] = "openai/gpt-oss-20b"
os.environ["ADMIN_API_KEY"] = "test-admin-key-0123456789abcdef"
os.environ["SCHEDULER_ENABLED"] = "false"
os.environ["CHAT_RATE_LIMIT"] = "1000/minute"
os.environ["DATA_REFRESH_MINUTES"] = "60"

import pytest  # noqa: E402

import chat  # noqa: E402
import llm  # noqa: E402
import market  # noqa: E402
from database import Base, SessionLocal, run_migrations  # noqa: E402
from llm import LLMError  # noqa: E402
from query import QueryPlan  # noqa: E402
from store import load_companies, seed_from_snapshot  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def schema():
    run_migrations()


@pytest.fixture(autouse=True)
def clean_state(schema):
    with SessionLocal() as db:
        for table in reversed(Base.metadata.sorted_tables):
            db.execute(table.delete())
        db.commit()
    chat.answer_cache.clear()
    market.history_cache.clear()
    from main import limiter
    limiter.reset()


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


@pytest.fixture
def companies(db):
    seed_from_snapshot(db)
    return load_companies(db)


class FakeModel:
    """Stands in for the language model. Set `plan_result` and `pieces` per test."""

    configured = True

    def __init__(self):
        self.plan_result = QueryPlan(intent="screen", sort_by="roe", limit=3)
        self.pieces = ["COLPAL has the highest ROE at 81.59%."]
        self.write_error: LLMError | None = None
        self.plan_calls = []
        self.facts = None

    async def plan(self, question, history, companies):
        self.plan_calls.append((question, history))
        if isinstance(self.plan_result, Exception):
            raise self.plan_result
        return self.plan_result

    async def write(self, question, facts):
        self.facts = facts
        for piece in self.pieces:
            yield piece
        if self.write_error:
            raise self.write_error

    async def close(self):
        pass


@pytest.fixture
def fake_model(monkeypatch):
    model = FakeModel()
    monkeypatch.setattr(llm, "model", model)
    return model


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from main import app

    with TestClient(app) as test_client:
        yield test_client
