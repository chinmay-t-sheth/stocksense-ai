"""Application settings, read once from the environment (and .env for local runs)."""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

MIN_ADMIN_KEY_LENGTH = 24


def _text(name: str, default: str = "") -> str:
    return os.getenv(name, "").strip() or default


def _integer(name: str, default: int, minimum: int) -> int:
    raw = _text(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a whole number") from exc
    if value < minimum:
        raise RuntimeError(f"{name} must be at least {minimum}")
    return value


def _flag(name: str, default: bool) -> bool:
    raw = _text(name).lower()
    if not raw:
        return default
    if raw not in {"true", "false"}:
        raise RuntimeError(f"{name} must be 'true' or 'false'")
    return raw == "true"


@dataclass(frozen=True)
class Settings:
    database_url: str
    groq_api_key: str
    groq_model: str
    admin_api_key: str
    scheduler_enabled: bool
    data_refresh_minutes: int
    chat_rate_limit: str
    chat_log_retention_days: int
    forwarded_allow_ips: str
    port: int


def load_settings() -> Settings:
    admin_key = _text("ADMIN_API_KEY")
    if admin_key and len(admin_key) < MIN_ADMIN_KEY_LENGTH:
        raise RuntimeError(f"ADMIN_API_KEY must be at least {MIN_ADMIN_KEY_LENGTH} characters")
    return Settings(
        database_url=_text("DATABASE_URL", f"sqlite:///{BASE_DIR / 'data' / 'stocksense.db'}"),
        groq_api_key=_text("GROQ_API_KEY"),
        groq_model=_text("GROQ_MODEL", "openai/gpt-oss-20b"),
        admin_api_key=admin_key,
        scheduler_enabled=_flag("SCHEDULER_ENABLED", True),
        data_refresh_minutes=_integer("DATA_REFRESH_MINUTES", 60, 15),
        chat_rate_limit=_text("CHAT_RATE_LIMIT", "20/minute"),
        chat_log_retention_days=_integer("CHAT_LOG_RETENTION_DAYS", 30, 1),
        forwarded_allow_ips=_text("FORWARDED_ALLOW_IPS", "127.0.0.1"),
        port=_integer("PORT", 7860, 1),
    )


settings = load_settings()
