"""Two-level agent state: per-session history and evidence, per-turn counters and caches."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

from tapnow_agent.llm import LLMResponse, ToolCall, Usage
from tapnow_agent.tools.registry import ToolResult

SKIPPED_ERROR = {
    "type": "skipped",
    "message": "本轮已终止，该调用未执行",
    "retryable": False,
    "hint": "",
}


@dataclass
class Step:
    """One tool call in the evidence ledger (S1, S2, ...)."""

    step_id: str
    turn_index: int
    tool: str
    arguments: str
    result_text: str
    ok: bool
    row_count: int
    truncated: bool
    cache_hit: bool
    executed_sql: list[str]


@dataclass
class Entry:
    """A history message tagged with its turn, and the step it carries when it is a tool result."""

    turn: int
    message: dict[str, Any]
    step_id: str | None = None


@dataclass
class CachedCall:
    count: int
    result: ToolResult
    step_id: str


@dataclass
class TurnState:
    turn_index: int
    tool_calls: int = 0
    turn_tokens: int = 0
    consecutive_nonretryable: int = 0
    last_error_key: str | None = None
    same_error_repeat: int = 0
    seen_fingerprints: dict[str, CachedCall] = field(default_factory=dict)
    stop_reason: str | None = None

    def add_usage(self, usage: Usage) -> None:
        self.turn_tokens += usage.input_tokens + usage.output_tokens

    def note_result(self, tool: str, result: ToolResult) -> None:
        """Update error counters after an executed (not cached) call."""
        if result.ok:
            self.consecutive_nonretryable = 0
            self.last_error_key = None
            self.same_error_repeat = 0
            return
        assert result.error is not None
        if result.error["retryable"]:
            self.consecutive_nonretryable = 0
        else:
            self.consecutive_nonretryable += 1
        key = f"{tool}:{result.error['type']}"
        self.same_error_repeat = self.same_error_repeat + 1 if key == self.last_error_key else 1
        self.last_error_key = key


@dataclass
class SessionState:
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    turn_count: int = 0
    entries: list[Entry] = field(default_factory=list)
    evidence: dict[str, Step] = field(default_factory=dict)
    cleared_steps: set[str] = field(default_factory=set)
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_tool_calls: int = 0

    def begin_turn(self, user_text: str) -> TurnState:
        self.turn_count += 1
        self.entries.append(Entry(self.turn_count, {"role": "user", "content": user_text}))
        return TurnState(turn_index=self.turn_count)

    def add_message(self, turn: int, message: dict[str, Any]) -> None:
        self.entries.append(Entry(turn, message))

    def append_assistant(self, turn: int, resp: LLMResponse) -> None:
        self.entries.append(Entry(turn, resp.assistant_message()))
        self.total_input_tokens += resp.usage.input_tokens
        self.total_output_tokens += resp.usage.output_tokens

    def record_step(
        self,
        turn: TurnState,
        call: ToolCall,
        result: ToolResult,
        warning: str | None = None,
        cache_hit: bool = False,
    ) -> Step:
        """Allocate an S#, store it in the ledger and append the tool message the model sees."""
        step_id = f"S{len(self.evidence) + 1}"
        text = result.to_text(step_id, warning)
        step = Step(
            step_id=step_id,
            turn_index=turn.turn_index,
            tool=call.name,
            arguments=call.arguments,
            result_text=text,
            ok=result.ok,
            row_count=result.row_count,
            truncated=result.truncated,
            cache_hit=cache_hit,
            executed_sql=result.executed_sql,
        )
        self.evidence[step_id] = step
        self.entries.append(
            Entry(
                turn.turn_index,
                {"role": "tool", "tool_call_id": call.id, "content": text},
                step_id,
            )
        )
        if not cache_hit:
            turn.tool_calls += 1
            self.total_tool_calls += 1
        return step

    def skip_calls(self, turn: int, calls: list[ToolCall]) -> None:
        """Answer every unexecuted tool_call so the next request is accepted by the API."""
        text = json.dumps(
            {
                "step_id": None,
                "ok": False,
                "data": None,
                "row_count": 0,
                "truncated": False,
                "error": SKIPPED_ERROR,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        for call in calls:
            self.entries.append(
                Entry(turn, {"role": "tool", "tool_call_id": call.id, "content": text})
            )
