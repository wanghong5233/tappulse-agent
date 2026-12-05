"""D3 task completion: golden fact recall (rule) plus Judge B behavior labels and checklist."""

from __future__ import annotations

import re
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
    has_required_facts: bool = False


_CLAUSE_SPLIT = re.compile(r"[,，。；;\n:：]")
_NEG_PREFIXES = ("不是", "并非", "不含", "不涉及", "排除", "除了")
_NEG_SUFFIXES = ("没有异常", "未见异常", "没出问题", "无异常", "没有变化", "未受影响")
_EMPTY_CUES = (
    "没有",
    "无数据",
    "无记录",
    "无样本",
    "无每日数据",
    "空结果",
    "不存在",
    "未找到",
    "查不到",
    "0 条",
    "0 个",
    "0 单",
    "0 笔",
    "零条",
    "尚无",
    "未收录",
)
_ZERO_RATE_CLAIM = re.compile(
    r"(?:失败率|报错率|超时率|非成功率|failure_rate)\s*(?:为|是|=|：|:|等于)\s*0(?:\.0+)?\s*%?"
)


def _answer_text(view: SessionView, fact: GoldenFact) -> str:
    if fact.turn is not None:
        return view.answers[fact.turn - 1] if fact.turn <= len(view.answers) else ""
    return "\n".join(view.answers)


def _empty_reported(text: str) -> bool:
    return any(cue in text for cue in _EMPTY_CUES) and not bool(_ZERO_RATE_CLAIM.search(text))


def _is_negated(text: str, start: int, end: int) -> bool:
    prefix = _CLAUSE_SPLIT.split(text[max(0, start - 10) : start])[-1].strip()
    if any(w in prefix for w in _NEG_PREFIXES) or prefix.endswith("非"):
        return True
    suffix = _CLAUSE_SPLIT.split(text[end : end + 12])[0]
    return any(w in suffix for w in _NEG_SUFFIXES)


def _category_present(text: str, expected: str) -> bool:
    if len(expected) == 10 and expected[4] == "-":
        key = expected[5:] if expected.startswith("2026-") else expected
        return key in numbers.extract_dates(text)
    for form in (expected, *ALIASES.get(expected, ())):
        escaped = re.escape(form)
        pattern = (
            re.compile(rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])", re.I)
            if form.isascii()
            else re.compile(escaped, re.I)
        )
        for m in pattern.finditer(text):
            if not _is_negated(text, m.start(), m.end()):
                return True
    return False


def fact_found(text: str, fact: GoldenFact, value: Any) -> bool:
    if fact.kind == "empty":
        return _empty_reported(text)
    if fact.kind in ("number", "quantile"):
        return numbers.answer_has_number(text, float(value), fact.tolerance, unit=fact.unit)
    if fact.kind == "date_range":
        dates = numbers.extract_dates(text)
        return all(
            (str(v)[5:] if str(v).startswith("2026-") else str(v)) in dates for v in value
        )
    return _category_present(text, str(value))


def fact_recall(
    view: SessionView, case: EvalCase, golden: dict[str, Any]
) -> tuple[float, dict[str, bool], bool]:
    if not case.golden_facts:
        return 1.0, {}, False
    found = {f.id: fact_found(_answer_text(view, f), f, golden[f.id]) for f in case.golden_facts}
    required = [f for f in case.golden_facts if f.required]
    if not required:
        return 1.0, found, False
    return sum(found[f.id] for f in required) / len(required), found, True


def score_completion(
    view: SessionView, case: EvalCase, golden: dict[str, Any], judge: JudgeBResult | None
) -> CompletionResult:
    recall, facts, has_required = fact_recall(view, case, golden)
    base_evidence: dict[str, Any] = {
        "fact_recall": round(recall, 3),
        "facts": facts,
        "has_required_facts": has_required,
    }
    if judge is None:
        dim = DimScore(None, "judge_error: Judge B unavailable", base_evidence)
        return CompletionResult(dim, recall, None, facts=facts, has_required_facts=has_required)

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
        DimScore(max(0.0, min(100.0, raw)), reason, evidence),
        recall,
        match,
        mismatches,
        hit,
        facts,
        has_required,
    )
