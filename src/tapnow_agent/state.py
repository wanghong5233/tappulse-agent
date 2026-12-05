"""Two-level agent state and externalizable evidence artifact store (ARCHITECTURE §2.1, §2.3)."""

from __future__ import annotations

import json
import uuid
from collections.abc import ValuesView
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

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
    error_type: str | None = None
    pinned: bool = False
    full_data: dict[str, Any] | None = None


class ArtifactStore(Protocol):
    """Pluggable store for full tool outputs; keeps context slim while preserving raw artifacts."""

    def put(self, step: Step) -> None: ...
    def get(self, step_id: str) -> Step | None: ...
    def __getitem__(self, step_id: str) -> Step: ...
    def __contains__(self, step_id: object) -> bool: ...
    def __len__(self) -> int: ...
    def values(self) -> ValuesView[Step] | list[Step]: ...


class InMemoryArtifactStore:
    """Default zero-IO store used during standard in-process sessions and eval runs."""

    def __init__(self) -> None:
        self._items: dict[str, Step] = {}

    def put(self, step: Step) -> None:
        self._items[step.step_id] = step

    def get(self, step_id: str) -> Step | None:
        return self._items.get(step_id)

    def __getitem__(self, step_id: str) -> Step:
        return self._items[step_id]

    def __contains__(self, step_id: object) -> bool:
        return step_id in self._items

    def __len__(self) -> int:
        return len(self._items)

    def values(self) -> ValuesView[Step]:
        return self._items.values()


class FileArtifactStore(InMemoryArtifactStore):
    """Externalizes un-truncated Step payloads (`full_data`) as per-step JSON files on disk."""

    def __init__(self, root_dir: Path, session_id: str) -> None:
        super().__init__()
        self.session_dir = root_dir / session_id

    def put(self, step: Step) -> None:
        super().put(step)
        self.session_dir.mkdir(parents=True, exist_ok=True)
        target = self.session_dir / f"{step.step_id}.json"
        target.write_text(
            json.dumps(asdict(step), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def load_from_disk(self, step_id: str) -> dict[str, Any] | None:
        target = self.session_dir / f"{step_id}.json"
        if not target.exists():
            return None
        return json.loads(target.read_text(encoding="utf-8"))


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
    permission_denials: int = 0
    consecutive_nonretryable: int = 0
    last_error_key: str | None = None
    same_error_repeat: int = 0
    seen_fingerprints: dict[str, CachedCall] = field(default_factory=dict)
    stop_reason: str | None = None

    def add_usage(self, usage: Usage) -> None:
        self.turn_tokens += usage.input_tokens + usage.output_tokens

    def note_permission_denial(self) -> None:
        """Permission denials are monotonic within a turn (cannot be laundered by SELECT)."""
        self.permission_denials += 1

    def note_result(self, tool: str, result: ToolResult) -> None:
        """Update error counters after an executed (not cached) call."""
        if result.ok:
            self.consecutive_nonretryable = 0
            self.last_error_key = None
            self.same_error_repeat = 0
            return
        assert result.error is not None
        if result.error["type"] == "permission_denied":
            self.note_permission_denial()
            return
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
    evidence: ArtifactStore = field(default_factory=InMemoryArtifactStore)
    cleared_steps: set[str] = field(default_factory=set)
    pinned_keys: set[str] = field(default_factory=set)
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
        pin_candidate: bool = False,
    ) -> Step:
        """Allocate an S#, store full artifact in `evidence`, append bounded view to history."""
        step_id = f"S{len(self.evidence) + 1}"
        text = result.to_text(step_id, warning)
        pinned = False
        if pin_candidate and result.ok and not cache_hit:
            pin_key = f"{call.name}:{' '.join(call.arguments.split()).lower()}"
            if call.name == "get_schema":
                pin_key = "get_schema"
            if pin_key not in self.pinned_keys:
                self.pinned_keys.add(pin_key)
                pinned = True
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
            error_type=result.error["type"] if result.error else None,
            pinned=pinned,
            full_data=result.full_data,
        )
        self.evidence.put(step)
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
