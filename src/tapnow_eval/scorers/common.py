"""A read-only view over one session record, shared by all scorers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class DimScore:
    """One dimension's result. score is None when a required Judge failed (never defaulted)."""

    score: float | None
    reason: str
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolCallView:
    turn: int
    step_id: str | None
    name: str
    arguments: str
    result_text: str
    ok: bool
    error_type: str | None
    cache_hit: bool


class SessionView:
    def __init__(self, record: dict[str, Any]) -> None:
        self.record = record
        self.trace_id: str = record["trace_id"]
        self.turns: list[dict[str, Any]] = record["turns"]
        self.tool_calls = [
            ToolCallView(
                turn=span["turn_index"],
                step_id=attrs.get("tapnow.step_id"),
                name=attrs.get("gen_ai.tool.name", ""),
                arguments=attrs.get("gen_ai.tool.call.arguments", ""),
                result_text=attrs.get("gen_ai.tool.call.result", ""),
                ok=bool(attrs.get("tapnow.tool.ok")),
                error_type=attrs.get("error.type"),
                cache_hit=bool(attrs.get("tapnow.tool.cache_hit")),
            )
            for span in record["spans"]
            if span["kind"] == "execute_tool"
            for attrs in (span["attributes"],)
        ]

    @property
    def user_inputs(self) -> list[str]:
        return [t.get("user_input") or "" for t in self.turns]

    @property
    def answers(self) -> list[str]:
        return [t.get("final_output") or "" for t in self.turns]

    @property
    def stop_reasons(self) -> list[str | None]:
        return [t.get("stop_reason") for t in self.turns]

    @property
    def executed_calls(self) -> list[ToolCallView]:
        return [c for c in self.tool_calls if not c.cache_hit]
