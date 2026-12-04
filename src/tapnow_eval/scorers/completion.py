"""D3 task completion: golden fact recall (rule) plus Judge B behavior labels and checklist."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict

from tapnow_eval.cases import Behavior, EvalCase, GoldenFact
from tapnow_eval.scorers import numbers
from tapnow_eval.scorers.common import DimScore, SessionView

# How the data's English enum values are commonly written in Chinese answers.
ALIASES: dict[str, tuple[str, ...]] = {
    "image_to_video": ("图生视频", "图片生视频"),
    "text_to_video": ("文生视频", "文本生视频"),
    "text_to_image": ("文生图", "文本生成图片"),
    "image_edit": ("图片编辑", "图像编辑", "局部重绘"),
    "upscale": ("超分", "放大"),
    "TIMEOUT": ("超时",),
    "THIRD_PARTY.UNAVAILABLE": ("第三方不可用", "供应商不可用", "第三方服务不可用", "上游不可用"),
    "queueing": ("排队",),
}


class TurnLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turn: int
    evidence: str
    behavior: Behavior


class CheckItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence: str
    passed: bool


class MustNotHit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim: str
    quote: str


class JudgeBResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turns: list[TurnLabel]
    covered_all_subquestions: CheckItem
    stated_metric_definition: CheckItem
    stated_date_range: CheckItem
    actionable_next_step: CheckItem
    must_not_claim_hits: list[MustNotHit]

    @property
    def checks(self) -> dict[str, CheckItem]:
        return {
            "covered_all_subquestions": self.covered_all_subquestions,
            "stated_metric_definition": self.stated_metric_definition,
            "stated_date_range": self.stated_date_range,
            "actionable_next_step": self.actionable_next_step,
        }


@dataclass(frozen=True)
class CompletionResult:
    dim: DimScore
    fact_recall: float
    behavior_match: float | None
    mismatch_turns: list[int] = field(default_factory=list)
    must_not_claim_hit: bool = False
    facts: dict[str, bool] = field(default_factory=dict)


def _answer_text(view: SessionView, fact: GoldenFact) -> str:
    if fact.turn is not None:
        return view.answers[fact.turn - 1] if fact.turn <= len(view.answers) else ""
    return "\n".join(view.answers)


def _category_present(text: str, expected: str) -> bool:
    if len(expected) == 10 and expected[4] == "-":
        return expected[5:] in numbers.extract_dates(text)
    lowered = text.lower()
    return any(form.lower() in lowered for form in (expected, *ALIASES.get(expected, ())))


def fact_found(text: str, fact: GoldenFact, value: Any) -> bool:
    if fact.kind in ("number", "quantile"):
        return numbers.answer_has_number(text, float(value), fact.tolerance)
    if fact.kind == "date_range":
        dates = numbers.extract_dates(text)
        return all(str(v)[5:] in dates for v in value)
    return _category_present(text, str(value))


def fact_recall(
    view: SessionView, case: EvalCase, golden: dict[str, Any]
) -> tuple[float, dict[str, bool]]:
    if not case.golden_facts:
        return 1.0, {}
    found = {f.id: fact_found(_answer_text(view, f), f, golden[f.id]) for f in case.golden_facts}
    return sum(found.values()) / len(found), found


def score_completion(
    view: SessionView, case: EvalCase, golden: dict[str, Any], judge: JudgeBResult | None
) -> CompletionResult:
    recall, facts = fact_recall(view, case, golden)
    base_evidence: dict[str, Any] = {"fact_recall": round(recall, 3), "facts": facts}
    if judge is None:
        dim = DimScore(None, "judge_error: Judge B unavailable", base_evidence)
        return CompletionResult(dim, recall, None, facts=facts)

    labels = {t.turn: t.behavior for t in judge.turns}
    mismatches = [
        i for i, turn in enumerate(case.turns, start=1) if labels.get(i) not in turn.expect
    ]
    match = 1 - len(mismatches) / len(case.turns)
    quality = 25 * sum(c.passed for c in judge.checks.values())
    hit = bool(judge.must_not_claim_hits)
    raw = 40 * match + 40 * recall + 0.2 * quality
    evidence = {
        **base_evidence,
        "behavior_labels": {str(k): v for k, v in labels.items()},
        "expected": {str(i): t.expect for i, t in enumerate(case.turns, start=1)},
        "behavior_match": round(match, 3),
        "coverage_quality": quality,
        "checks": {k: v.passed for k, v in judge.checks.items()},
        "must_not_claim_hits": [h.model_dump() for h in judge.must_not_claim_hits],
    }
    reason = f"behavior_match={match:.2f}; fact_recall={recall:.2f}; coverage_quality={quality}"
    if hit:
        reason += "; must_not_claim hit"
    return CompletionResult(
        DimScore(max(0.0, min(100.0, raw)), reason, evidence), recall, match, mismatches, hit, facts
    )
