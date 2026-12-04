"""Runtime configuration: .env loading and fixed product constants."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "tappulse.db"

AS_OF_DATE = "2026-12-01"
DATA_START = "2026-10-01"
DATA_END = "2026-11-30"
DATA_SEED = 20261204
DATA_SNAPSHOT_AT = "2026-12-01T02:00:00+08:00"

TEMPERATURE = 0.3
LLM_SEED = 20261204
MAX_TOOL_STEPS = 10
TURN_TOKEN_BUDGET = 100_000
RESULT_MAX_ROWS = 30
RESULT_MAX_CHARS = 4_000
SQL_TIMEOUT_S = 2.0
LLM_MAX_RETRIES = 3


@dataclass(frozen=True)
class ModelEndpoint:
    base_url: str
    api_key: str
    model: str


@dataclass(frozen=True)
class Settings:
    agent: ModelEndpoint
    judge: ModelEndpoint | None
    judge2: ModelEndpoint | None
    enable_thinking: bool


def _endpoint(prefix: str, fallback: ModelEndpoint | None) -> ModelEndpoint | None:
    model = os.getenv(f"{prefix}_MODEL", "").strip()
    if not model:
        return None
    default_url = fallback.base_url if fallback else ""
    default_key = fallback.api_key if fallback else ""
    base_url = os.getenv(f"{prefix}_BASE_URL", "").strip() or default_url
    api_key = os.getenv(f"{prefix}_API_KEY", "").strip() or default_key
    if not base_url or not api_key:
        raise ValueError(f"{prefix}: base_url and api_key are required (set {prefix}_* or LLM_*)")
    return ModelEndpoint(base_url=base_url, api_key=api_key, model=model)


def load_settings(env_file: Path | None = None) -> Settings:
    """Load settings from .env; Judge endpoints fall back to LLM_* for URL and key."""
    load_dotenv(env_file or PROJECT_ROOT / ".env", override=False)
    agent = _endpoint("LLM", None)
    if agent is None:
        raise ValueError("LLM_MODEL is not set; copy .env.example to .env and fill it in")
    return Settings(
        agent=agent,
        judge=_endpoint("JUDGE", agent),
        judge2=_endpoint("JUDGE2", agent),
        enable_thinking=os.getenv("LLM_ENABLE_THINKING", "false").strip().lower() == "true",
    )
