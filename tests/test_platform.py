import asyncio
import json

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

import database
from cache import TTLCache
from config import BASE_DIR, load_settings
from database import Base, engine


def test_migrations_match_the_models():
    live = inspect(engine)
    for table in Base.metadata.sorted_tables:
        columns = {c["name"] for c in live.get_columns(table.name)}
        assert columns == set(table.columns.keys()), table.name


def test_upgrade_keeps_existing_data(tmp_path, monkeypatch):
    import dataclasses

    import config
    url = f"sqlite:///{tmp_path}/old.db"
    monkeypatch.setattr(config, "settings", dataclasses.replace(config.settings, database_url=url))
    alembic = Config(str(BASE_DIR / "alembic.ini"))
    alembic.attributes["embedded"] = True
    old = database.make_engine(url)
    command.upgrade(alembic, "7a1d2f4b9c10")
    with old.begin() as connection:
        connection.execute(text("INSERT INTO users (username, password_hash) VALUES ('a', 'b')"))
    command.upgrade(alembic, "head")
    command.upgrade(alembic, "head")  # starting twice is safe
    with old.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM users")).scalar() == 1
    assert "fundamentals" in inspect(old).get_table_names()
    old.dispose()


def test_cache_expires_and_evicts_least_recently_used():
    now = [0.0]
    cache = TTLCache(ttl_seconds=10, max_entries=2, clock=lambda: now[0])
    cache.set("a", 1)
    cache.set("b", 2)
    assert cache.get("a") == 1
    cache.set("c", 3)
    assert cache.get("b") is None and cache.get("a") == 1
    now[0] = 10
    assert cache.get("a") is None and len(cache) == 1


@pytest.mark.parametrize("name, value", [("ADMIN_API_KEY", "short"), ("DATA_REFRESH_MINUTES", "1"),
                                         ("PORT", "abc"), ("SCHEDULER_ENABLED", "yes")])
def test_bad_settings_stop_startup(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError):
        load_settings()


def test_mcp_tools_work_inside_an_event_loop(companies, capsys):
    """The old tool silently fell back to the snapshot because it nested event loops."""
    import mcp_server

    async def call(name, arguments):
        content = await mcp_server.mcp.call_tool(name, arguments)
        blocks = content[0] if isinstance(content, tuple) else content
        return json.loads(blocks[0].text)

    async def go():
        info = await call("get_stock_info", {"symbol": "tcs"})
        screen = await call("screen_stocks", {"sort_by": "roe", "limit": 2})
        missing = await call("get_intraday_ranking", {})
        return info, screen, missing

    info, screen, missing = asyncio.run(go())
    assert info["symbol"] == "TCS" and info["source"] == "snapshot"
    assert [row["symbol"] for row in screen["rows"]] == ["COLPAL", "NESTLEIND"]
    assert "No intraday ranking" in missing["message"]
    assert capsys.readouterr().out == ""


def test_docker_context_excludes_secrets_and_local_state():
    patterns = (BASE_DIR / ".dockerignore").read_text().splitlines()
    for required in (".env", ".git", "venv", ".cache", "data", "*.csv", "new.py"):
        assert required in patterns
