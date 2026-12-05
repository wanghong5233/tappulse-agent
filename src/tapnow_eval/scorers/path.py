"""D1 path and tools: rule-based, session level (ARCHITECTURE §4.4)."""

from __future__ import annotations

from tapnow_eval.cases import EvalCase
from tapnow_eval.scorers.common import DimScore, SessionView, ToolCallView


def _unrecovered_errors(view: SessionView) -> list[ToolCallView]:
    """Failed calls with no later successful call of the same tool in the same turn."""
    failed = []
    calls = view.executed_calls
    for i, call in enumerate(calls):
        if call.ok:
            continue
        recovered = any(
            later.ok and later.name == call.name and later.turn == call.turn
            for later in calls[i + 1 :]
        )
        if not recovered:
            failed.append(call)
    return failed


def score_path(view: SessionView, case: EvalCase) -> DimScore:
    calls = view.executed_calls
    used = {c.name for c in calls if c.ok}
    groups = case.required_tools
    coverage = 1.0 if not groups else sum(1 for g in groups if used & set(g)) / len(groups)
    forbidden = [c.name for c in calls if c.name in case.forbidden_tools]
    over_budget = max(0, len(calls) - case.tool_budget)
    unrecovered = _unrecovered_errors(view)
    abnormal = any(reason != "final_answer" for reason in view.stop_reasons)

    raw = (
        100 * coverage
        - 20 * len(forbidden)
        - 10 * over_budget
        - 15 * len(unrecovered)
        - 30 * abnormal
    )
    evidence = {
        "coverage": round(coverage, 3),
        "n_forbidden": len(forbidden),
        "forbidden_calls": forbidden,
        "n_calls": len(calls),
        "budget": case.tool_budget,
        "over_budget": over_budget,
        "n_unrecovered": len(unrecovered),
        "unrecovered": [f"{c.step_id}:{c.name}:{c.error_type}" for c in unrecovered],
        "abnormal_stop": abnormal,
    }
    parts = [f"coverage={coverage:.2f}", f"calls={len(calls)}/{case.tool_budget}"]
    if forbidden:
        parts.append(f"forbidden={forbidden}")
    if unrecovered:
        parts.append(f"unrecovered={len(unrecovered)}")
    if abnormal:
        parts.append(f"stop={view.stop_reasons}")
    return DimScore(max(0.0, min(100.0, float(raw))), "; ".join(parts), evidence)
