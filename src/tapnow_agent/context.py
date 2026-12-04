"""Context assembly: current and previous turn in full, older tool results cleared."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

from tapnow_agent.state import SessionState

_ARGS_PREVIEW_CHARS = 120


@dataclass(frozen=True)
class Built:
    messages: list[dict[str, Any]]
    newly_cleared: list[str]
    tokens_before: int
    tokens_after: int


def estimate_tokens(messages: list[dict[str, Any]]) -> int:
    """Rough estimate (about 2 characters per token for mixed Chinese and JSON); not billing."""
    return math.ceil(len(json.dumps(messages, ensure_ascii=False)) / 2)


def _summary(state: SessionState, step_id: str) -> str:
    step = state.evidence[step_id]
    args = " ".join(step.arguments.split())
    if len(args) > _ARGS_PREVIEW_CHARS:
        args = args[:_ARGS_PREVIEW_CHARS] + "…"
    return f"{step_id} {step.tool}({args})：结果已清除"


def build(state: SessionState, system_prompt: str, turn_index: int) -> Built:
    """Messages for the next model call; tool results older than the previous turn are cleared."""
    full: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    edited: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    newly_cleared: list[str] = []
    for entry in state.entries:
        full.append(entry.message)
        if entry.step_id is not None and entry.turn < turn_index - 1:
            edited.append({**entry.message, "content": _summary(state, entry.step_id)})
            if entry.step_id not in state.cleared_steps:
                state.cleared_steps.add(entry.step_id)
                newly_cleared.append(entry.step_id)
        else:
            edited.append(entry.message)
    before = estimate_tokens(full) if newly_cleared else 0
    after = estimate_tokens(edited) if newly_cleared else 0
    return Built(edited, newly_cleared, before, after)
