"""Four-pillar context management: protection, pruning, deterministic compaction, offloading."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

from tapnow_agent.state import SessionState, Step

_ARGS_PREVIEW_CHARS = 80


@dataclass(frozen=True)
class Built:
    messages: list[dict[str, Any]]
    newly_cleared: list[str]
    tokens_before: int
    tokens_after: int
    pruned_steps: list[str] = field(default_factory=list)
    pinned_steps: list[str] = field(default_factory=list)


def estimate_tokens(messages: list[dict[str, Any]]) -> int:
    """Rough estimate (about 2 characters per token for mixed Chinese and JSON); not billing."""
    return math.ceil(len(json.dumps(messages, ensure_ascii=False)) / 2)


def _preview_args(arguments: str) -> str:
    args = " ".join(arguments.split())
    if len(args) > _ARGS_PREVIEW_CHARS:
        return args[:_ARGS_PREVIEW_CHARS] + "…"
    return args


def _micro_digest(step: Step) -> str:
    """Deterministic micro-digest for compacted steps (zero LLM hallucination risk)."""
    parts = [f"rows={step.row_count}"]
    data = step.full_data
    if isinstance(data, dict):
        if step.tool == "metric_timeseries":
            anom = data.get("anomalous_dates") or []
            parts.append(f"anomalous={len(anom)}")
        elif step.tool == "compare_segments":
            segs = data.get("segments") or []
            if segs and isinstance(segs[0], dict):
                parts.append(f"top={segs[0].get('value')}")
        elif step.tool == "run_sql":
            cols = data.get("columns") or []
            parts.append(f"cols={len(cols)}")
        elif step.tool == "profile_data_quality":
            dups = data.get("duplicate_copies_by_day") or []
            parts.append(f"dup_days={len(dups)}")
    if step.truncated:
        parts.append("truncated=true")
    parts.append(f"ref={step.step_id}")
    preview = _preview_args(step.arguments)
    return f"{step.step_id} {step.tool}({preview})：结果已清除（{', '.join(parts)}）"


def _pruned_marker(step: Step) -> str:
    reason = "cache_hit" if step.cache_hit else f"error={step.error_type or 'failed'}"
    return f"{step.step_id} {step.tool}({_preview_args(step.arguments)})：已裁剪（{reason}）"


def _shrink_or_keep(original: str, replacement: str) -> str:
    return replacement if len(replacement) < len(original) else original


def build(state: SessionState, system_prompt: str, turn_index: int) -> Built:
    """Assemble messages with 4-pillar context hygiene:
    1. Protection: system invariants, user/assistant spine, and `pinned` metadata stay intact.
    2. Pruning: failed or duplicate tool outputs from finished turns fold immediately.
    3. Compaction: valid non-pinned outputs older than `turn_index - 1` become micro-digests.
    4. Offloading: full un-truncated payloads remain in `state.evidence` (`ArtifactStore`).
    """
    full: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    edited: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    newly_cleared: list[str] = []
    pruned_steps: list[str] = []
    pinned_steps: list[str] = []

    for entry in state.entries:
        full.append(entry.message)
        if entry.step_id is None:
            edited.append(entry.message)
            continue

        step = state.evidence[entry.step_id]
        raw_content = entry.message["content"]

        if step.pinned:
            edited.append(entry.message)
            pinned_steps.append(step.step_id)
            continue

        if entry.turn < turn_index and (not step.ok or step.cache_hit):
            folded = _shrink_or_keep(raw_content, _pruned_marker(step))
            edited.append({**entry.message, "content": folded})
            pruned_steps.append(step.step_id)
            if folded != raw_content and step.step_id not in state.cleared_steps:
                state.cleared_steps.add(step.step_id)
                newly_cleared.append(step.step_id)
            continue

        if entry.turn < turn_index - 1:
            digest = _shrink_or_keep(raw_content, _micro_digest(step))
            edited.append({**entry.message, "content": digest})
            if digest != raw_content and step.step_id not in state.cleared_steps:
                state.cleared_steps.add(step.step_id)
                newly_cleared.append(step.step_id)
            continue

        edited.append(entry.message)

    before = estimate_tokens(full) if newly_cleared else 0
    after = estimate_tokens(edited) if newly_cleared else 0
    return Built(edited, newly_cleared, before, after, pruned_steps, pinned_steps)
