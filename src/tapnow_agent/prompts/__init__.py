"""Versioned system prompts; the rendered text and its SHA-256 go into every trace."""

from __future__ import annotations

from pathlib import Path

from tapnow_agent.config import AS_OF_DATE, DATA_END, DATA_START

PROMPT_DIR = Path(__file__).parent
DEFAULT_PROMPT_VERSION = "system_v1"


def load_system_prompt(version: str = DEFAULT_PROMPT_VERSION) -> str:
    text = (PROMPT_DIR / f"{version}.md").read_text(encoding="utf-8")
    return (
        text.replace("{as_of_date}", AS_OF_DATE)
        .replace("{data_start}", DATA_START)
        .replace("{data_end}", DATA_END)
        .strip()
    )
