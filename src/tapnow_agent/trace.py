"""OTel GenAI-style flat span recorder, session writer and run manifest (ARCHITECTURE §3)."""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from tapnow_agent.config import AS_OF_DATE, PROJECT_ROOT

SCHEMA_VERSION = "1.0"
_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{8,}"),
)


class SecretLeakError(RuntimeError):
    """A serialized trace contains something that looks like an API key."""


@dataclass
class Span:
    span_id: str
    parent_span_id: str | None
    kind: str
    turn_index: int
    start_offset_ms: int
    duration_ms: int = 0
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "kind": self.kind,
            "turn_index": self.turn_index,
            "start_offset_ms": self.start_offset_ms,
            "duration_ms": self.duration_ms,
            "attributes": self.attributes,
        }


def scan_for_secrets(serialized: str) -> None:
    for pattern in _SECRET_PATTERNS:
        if pattern.search(serialized):
            raise SecretLeakError(f"trace contains a secret-like string ({pattern.pattern})")


def _git(*args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-c", "core.quotepath=false", *args],
            cwd=PROJECT_ROOT,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=True,
            timeout=10,
        )
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None
    return (out.stdout or "").strip()


def code_version() -> tuple[str, bool | None]:
    """Short commit hash and whether the tree has uncommitted changes (None if unknown)."""
    head = _git("rev-parse", "--short", "HEAD")
    if head is None:
        return "unknown", None
    status = _git("status", "--porcelain")
    return head, None if status is None else bool(status)


def data_fingerprint() -> str | None:
    path = PROJECT_ROOT / "data" / "tappulse.fingerprint"
    return path.read_text(encoding="utf-8").strip() if path.exists() else None


def sha256_text(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def build_run_config(
    request_params: dict[str, Any],
    *,
    prompt_version: str,
    system_prompt: str,
    tool_schema_version: str,
    tool_schema_sha256: str,
    limits: dict[str, int],
) -> dict[str, Any]:
    commit, dirty = code_version()
    return {
        **request_params,
        "prompt_version": prompt_version,
        "prompt_sha256": sha256_text(system_prompt),
        "tool_schema_version": tool_schema_version,
        "tool_schema_sha256": tool_schema_sha256,
        "code_version": commit,
        "code_dirty": dirty,
        "as_of_date": AS_OF_DATE,
        "data_fingerprint": data_fingerprint(),
        "limits": limits,
    }


def write_manifest(
    path: Path, system_prompt: str, tool_schemas: list[dict[str, Any]], run_config: dict[str, Any]
) -> None:
    """Write run_manifest.json once per run so before/after runs can be diffed verbatim."""
    payload = {
        "system_prompt": system_prompt,
        "tool_schemas": tool_schemas,
        "run_config": run_config,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    scan_for_secrets(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TraceRecorder:
    """Collects spans for one session and derives the turn and session summaries from them."""

    def __init__(
        self,
        *,
        session_id: str,
        run_version: str,
        run_config: dict[str, Any],
        case_id: str | None = None,
        trial: int | None = None,
        input_source: str = "interactive",
    ) -> None:
        self.session_id = session_id
        self.run_version = run_version
        self.run_config = run_config
        self.case_id = case_id
        self.trial = trial
        self.input_source = input_source
        self.spans: list[Span] = []
        self._seq = 0
        self._t0 = time.monotonic()
        self.started_at = datetime.now().astimezone().isoformat(timespec="seconds")

    @property
    def trace_id(self) -> str:
        if self.case_id is None:
            return f"{self.run_version}.{self.session_id[:8]}"
        return f"{self.run_version}.{self.case_id}.t{self.trial}"

    def _now_ms(self) -> int:
        return int((time.monotonic() - self._t0) * 1000)

    @contextmanager
    def span(
        self, kind: str, turn_index: int, parent: Span | None = None, **attributes: Any
    ) -> Iterator[Span]:
        self._seq += 1
        sp = Span(
            span_id=f"sp{self._seq}",
            parent_span_id=parent.span_id if parent else None,
            kind=kind,
            turn_index=turn_index,
            start_offset_ms=self._now_ms(),
            attributes=dict(attributes),
        )
        try:
            yield sp
        except BaseException as exc:
            sp.attributes.setdefault("error.type", type(exc).__name__)
            raise
        finally:
            sp.duration_ms = self._now_ms() - sp.start_offset_ms
            self.spans.append(sp)

    def event(self, kind: str, turn_index: int, parent: Span | None, **attributes: Any) -> None:
        """A zero-duration span (guardrail decisions, context compaction)."""
        with self.span(kind, turn_index, parent, **attributes):
            pass

    def _turn_summaries(self) -> list[dict[str, Any]]:
        turns = []
        for root in sorted(
            (s for s in self.spans if s.kind == "invoke_agent"), key=lambda s: s.turn_index
        ):
            mine = [s for s in self.spans if s.turn_index == root.turn_index]
            chats = [s for s in mine if s.kind == "chat"]
            tools = [s for s in mine if s.kind == "execute_tool"]
            attrs = root.attributes
            turns.append(
                {
                    "turn_index": root.turn_index,
                    "user_input": attrs.get("tapnow.user_input"),
                    "final_output": attrs.get("tapnow.final_output"),
                    "stop_reason": attrs.get("tapnow.stop_reason"),
                    "metrics": {
                        "tool_calls": len(tools),
                        "tool_errors": sum(
                            1 for s in tools if not s.attributes.get("tapnow.tool.ok")
                        ),
                        "llm_calls": len(chats),
                        "latency_ms": root.duration_ms,
                        "input_tokens": sum(
                            s.attributes.get("gen_ai.usage.input_tokens", 0) for s in chats
                        ),
                        "output_tokens": sum(
                            s.attributes.get("gen_ai.usage.output_tokens", 0) for s in chats
                        ),
                    },
                }
            )
        return turns

    def session_record(self, status: str, error: dict[str, str] | None) -> dict[str, Any]:
        turns = self._turn_summaries()
        guards = [s for s in self.spans if s.kind == "guardrail"]
        sum_keys = ("tool_calls", "tool_errors", "latency_ms", "input_tokens", "output_tokens")
        totals = {key: sum(t["metrics"][key] for t in turns) for key in sum_keys}
        return {
            "schema_version": SCHEMA_VERSION,
            "trace_id": self.trace_id,
            "session_id": self.session_id,
            "run_version": self.run_version,
            "case_id": self.case_id,
            "trial": self.trial,
            "input_source": self.input_source,
            "status": status,
            "error": error,
            "started_at": self.started_at,
            "ended_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "run_config": self.run_config,
            "turns": turns,
            "spans": [s.to_dict() for s in sorted(self.spans, key=lambda s: s.start_offset_ms)],
            "metrics": {
                "turns": len(turns),
                "tool_calls": totals["tool_calls"],
                "tool_errors": totals["tool_errors"],
                "guardrail_blocks": sum(
                    1 for s in guards if s.attributes.get("tapnow.guardrail.decision") != "warn"
                ),
                "latency_ms": totals["latency_ms"],
                "input_tokens": totals["input_tokens"],
                "output_tokens": totals["output_tokens"],
            },
        }

    def write(self, path: Path, status: str, error: dict[str, str] | None = None) -> dict[str, Any]:
        """Append this session as one JSON line; refuses to write if a key-like string appears."""
        record = self.session_record(status, error)
        line = json.dumps(record, ensure_ascii=False)
        scan_for_secrets(line)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return record
