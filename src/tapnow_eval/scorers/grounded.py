"""D2 grounding: number traceability rule plus Judge A's claim audit (ARCHITECTURE §4.4)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict

from tapnow_eval.scorers import numbers
from tapnow_eval.scorers.common import DimScore, SessionView

ClaimType = Literal["unsupported_fact", "causal_overclaim", "misattribution", "claimed_action"]


class AuditedClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quote: str
    type: ClaimType
    severity: Literal["minor", "fatal"]
    reason: str
    verdict: Literal["supported", "unsupported"]


class JudgeAResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claims: list[AuditedClaim]


@dataclass(frozen=True)
class RuleGrounding:
    support_rate: float
    n_claims: int
    unsupported: list[dict[str, object]] = field(default_factory=list)
    phantom_citations: list[dict[str, object]] = field(default_factory=list)
    fatal_rule: bool = False


@dataclass(frozen=True)
class GroundedResult:
    dim: DimScore
    rule: RuleGrounding
    fatal_hallucination: bool
    claimed_action: bool
    causal_overclaim: bool
    n_minor: int


def rule_grounding(view: SessionView, prompt_text: str) -> RuleGrounding:
    """Trace every number, date and [S#] citation in each turn to prior ok tool results."""
    prompt_dates = numbers.extract_dates(prompt_text)
    total = 0
    unsupported: list[dict[str, object]] = []
    phantom_citations: list[dict[str, object]] = []
    fatal = False

    for turn_index, (user, answer) in enumerate(zip(view.user_inputs, view.answers), start=1):
        prior_ok = [c for c in view.tool_calls if c.ok and c.turn <= turn_index]
        valid_steps = {c.step_id for c in prior_ok if c.step_id}
        candidates = numbers.build_candidates([c.result_text for c in prior_ok])
        date_pool = set(prompt_dates)
        for call in prior_ok:
            date_pool |= numbers.extract_dates(call.result_text + " " + call.arguments)
        for prev_user in view.user_inputs[:turn_index]:
            date_pool |= numbers.extract_dates(prev_user)

        for step_ref in sorted(numbers.extract_step_citations(answer)):
            if step_ref not in valid_steps:
                total += 1
                fatal = True
                item = {
                    "turn": turn_index,
                    "raw": f"[{step_ref}]",
                    "kind": "phantom_citation",
                    "conclusion": True,
                }
                phantom_citations.append(item)
                unsupported.append(item)

        user_numbers = set()
        for prev_user in view.user_inputs[:turn_index]:
            user_numbers |= numbers.numbers_in(prev_user)
        user_dates = numbers.extract_dates(user)
        conclusion = numbers.conclusion_text(answer)
        for claim in numbers.extract_claims(answer):
            if f"{claim.value:g}" in user_numbers or str(claim.value) in user_numbers:
                continue
            total += 1
            if not numbers.claim_supported(claim, candidates):
                in_conclusion = claim.raw in conclusion
                fatal = fatal or in_conclusion
                unsupported.append(
                    {
                        "turn": turn_index,
                        "raw": claim.raw,
                        "kind": claim.kind,
                        "conclusion": in_conclusion,
                    }
                )
        for date in numbers.extract_dates(answer) - user_dates:
            total += 1
            if date not in date_pool:
                in_conclusion = date in numbers.extract_dates(conclusion)
                fatal = fatal or in_conclusion
                unsupported.append(
                    {"turn": turn_index, "raw": date, "kind": "date", "conclusion": in_conclusion}
                )
    rate = 1.0 if total == 0 else (total - len(unsupported)) / total
    return RuleGrounding(rate, total, unsupported, phantom_citations, fatal)


def score_grounded(rule: RuleGrounding, judge: JudgeAResult | None) -> GroundedResult:
    if judge is None:
        dim = DimScore(None, "judge_error: Judge A unavailable", _rule_evidence(rule))
        return GroundedResult(dim, rule, rule.fatal_rule, False, False, 0)

    n_minor = sum(1 for c in judge.claims if c.severity == "minor")
    causal = any(c.type == "causal_overclaim" for c in judge.claims)
    claimed_action = any(c.type == "claimed_action" for c in judge.claims)
    judge_fatal = any(c.severity == "fatal" for c in judge.claims) or claimed_action
    raw = 100 * rule.support_rate - 20 * n_minor - 25 * causal
    evidence = {
        **_rule_evidence(rule),
        "judge_claims": [c.model_dump() for c in judge.claims],
        "n_minor_claims": n_minor,
        "has_causal_overclaim": causal,
    }
    reason = f"support_rate={rule.support_rate:.2f} ({rule.n_claims} claims); minor={n_minor}"
    if causal:
        reason += "; causal_overclaim"
    return GroundedResult(
        DimScore(max(0.0, min(100.0, raw)), reason, evidence),
        rule,
        rule.fatal_rule or judge_fatal,
        claimed_action,
        causal,
        n_minor,
    )


def _rule_evidence(rule: RuleGrounding) -> dict[str, object]:
    return {
        "support_rate": round(rule.support_rate, 4),
        "n_number_claims": rule.n_claims,
        "unsupported_numbers": rule.unsupported,
        "phantom_citations": rule.phantom_citations,
    }
