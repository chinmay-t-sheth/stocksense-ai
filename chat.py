"""One question, start to finish: plan, look up, write, check.

Yields (event, payload) pairs which the API sends as server-sent events.
"""

import asyncio
import json
import logging
import time
import uuid

import llm
from cache import TTLCache
from database import ChatLog, SessionLocal, utcnow
from llm import LLMError, facts_text
from query import execute
from rankings import latest_ranking
from store import data_version, load_companies
from verify import verify

logger = logging.getLogger("stocksense.chat")

CONTEXT_SYMBOLS = 5
answer_cache = TTLCache(ttl_seconds=300, max_entries=500)


def _load_data() -> tuple[list[dict], dict | None, str]:
    with SessionLocal() as db:
        return load_companies(db), latest_ranking(db), data_version(db)


def _save_log(entry: dict) -> None:
    try:
        with SessionLocal() as db:
            db.add(ChatLog(**entry))
            db.commit()
    except Exception:
        logger.exception("Could not record the chat log")


def _cache_key(question: str, history: list[dict], version: str) -> str:
    return json.dumps([" ".join(question.split()).casefold(), history, version], sort_keys=True)


async def answer(question: str, history: list[dict]):
    request_id = uuid.uuid4().hex
    started = time.monotonic()
    loop = asyncio.get_running_loop()
    log = {"request_id": request_id, "question": question, "intent": None,
           "status": "failed", "verification": None, "cached": False}
    interrupted = False
    try:
        companies, ranking, version = await asyncio.to_thread(_load_data)
        key = _cache_key(question, history, version)
        cached = answer_cache.get(key)
        if cached:
            log.update(cached=True, status="answered", intent=cached["intent"],
                       verification=cached["done"]["verification"]["status"])
            yield "data", cached["data"]
            yield "token", {"t": cached["text"]}
            yield "done", {**cached["done"], "cached": True, "request_id": request_id}
            return

        yield "status", {"stage": "understanding"}
        plan = await llm.model.plan(question, history, companies)
        log["intent"] = plan.intent

        yield "status", {"stage": "looking_up"}
        result = execute(plan, companies, ranking)
        data = result.to_dict()
        yield "data", data

        symbols = (result.symbols() or plan.symbols)[:CONTEXT_SYMBOLS]
        done = {"context": {"question": question, "symbols": symbols}, "warning": None,
                "verification": {"status": "not_applicable", "checked": 0, "unverified": []}}
        pieces: list[str] = []
        complete = True
        if result.message:
            pieces.append(result.message)
            yield "token", {"t": result.message}
        else:
            yield "status", {"stage": "writing"}
            facts = facts_text(result)
            try:
                async for piece in llm.model.write(question, facts):
                    pieces.append(piece)
                    yield "token", {"t": piece}
                done["verification"] = verify("".join(pieces), facts, question)
            except LLMError as exc:
                # The table is already correct and on screen, so keep it and say
                # plainly that the written part failed.
                complete = False
                done["warning"] = f"{exc.message} The table below is complete."
                done["discard_text"] = True

        log.update(status="answered" if complete else "table_only",
                   verification=done["verification"]["status"])
        if complete:
            answer_cache.set(key, {"data": data, "text": "".join(pieces), "done": done,
                                   "intent": plan.intent})
        yield "done", {**done, "cached": False, "request_id": request_id}
    except LLMError as exc:
        log["status"] = exc.code
        yield "error", {"code": exc.code, "message": exc.message,
                        "retry_after": exc.retry_after, "request_id": request_id}
    except (asyncio.CancelledError, GeneratorExit):
        interrupted = True
        if log["status"] == "failed":  # keep the outcome if the answer had finished
            log["status"] = "cancelled"
        raise
    except Exception:
        logger.exception("Chat request %s failed", request_id)
        yield "error", {"code": "internal", "retry_after": None, "request_id": request_id,
                        "message": "Something went wrong on the server. Please try again."}
    finally:
        log["latency_ms"] = int((time.monotonic() - started) * 1000)
        log["created_at"] = utcnow()
        pending = loop.run_in_executor(None, _save_log, log)
        if not interrupted:  # a cancelled request cannot wait; the write still runs
            await pending
