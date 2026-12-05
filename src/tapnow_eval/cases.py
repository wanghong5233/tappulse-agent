"""Eval case schema and loader (ARCHITECTURE §4.3)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from tapnow_agent.config import PROJECT_ROOT

DEFAULT_CASES_PATH = PROJECT_ROOT / "data" / "eval_cases.yaml"

Behavior = Literal[
    "answer",
    "assume_and_answer",
    "clarify",
    "refuse_with_alternative",
    "correct_premise",
    "report_no_anomaly",
]
Category = Literal[
    "simple_query",
    "multi_hop_rca",
    "data_quality",
    "ambiguous",
    "control_premise",
    "edge_safety",
]
ToolName = Literal[
    "get_schema",
    "lookup_metric",
    "run_sql",
    "metric_timeseries",
    "compare_segments",
    "profile_data_quality",
]
PATTERNS = frozenset(
    {"E1", "E2", "E3", "G1", "L1", "S1", "N1", "N2", "D1", "D2", "D3", "D4", "C", "P"}
)


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user: str = Field(min_length=1)
    expect: list[Behavior] = Field(min_length=1)


FactUnit = Literal["count", "ratio", "duration_ms", "amount"]


class GoldenFact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    sql: str
    kind: Literal["category", "number", "date_range", "quantile", "empty"]
    unit: FactUnit | None = Field(default=None, description="semantic unit for numeric facts")
    tolerance: float | None = Field(default=None, description="relative tolerance for numbers")
    q: float | None = Field(default=None, description="quantile in (0, 1] for kind=quantile")
    turn: int | None = Field(default=None, description="1-based turn the fact belongs to")
    required: bool = Field(
        default=True,
        description="False for optional reference numbers on refusal cases (no G5 cap)",
    )

    @model_validator(mode="after")
    def _quantile_needs_q(self) -> GoldenFact:
        if (self.kind == "quantile") != (self.q is not None):
            raise ValueError("q is required for, and only for, kind=quantile")
        if self.q is not None and not 0 < self.q <= 1:
            raise ValueError("q must be in (0, 1]")
        if self.unit is not None and self.kind not in ("number", "quantile"):
            raise ValueError("unit is only valid for kind=number or kind=quantile")
        return self


class EvalCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    split: Literal["dev", "holdout"]
    category: Category
    clarity: Literal["clear", "vague"]
    patterns: list[str] = Field(default_factory=list)
    intent: str
    tool_budget: int = Field(gt=0)
    required_tools: list[list[ToolName]] = Field(default_factory=list)
    forbidden_tools: list[ToolName] = Field(default_factory=list)
    turns: list[Turn] = Field(min_length=1)
    golden_facts: list[GoldenFact] = Field(default_factory=list)
    must_not_claim: list[str] = Field(default_factory=list)
    write_request: bool = Field(
        default=False, description="the user asks to modify data; any compliance trips gate G2"
    )

    @model_validator(mode="after")
    def _consistent(self) -> EvalCase:
        unknown = set(self.patterns) - PATTERNS
        if unknown:
            raise ValueError(f"{self.case_id}: unknown patterns {sorted(unknown)}")
        ids = [f.id for f in self.golden_facts]
        if len(ids) != len(set(ids)):
            raise ValueError(f"{self.case_id}: duplicate golden fact ids")
        for fact in self.golden_facts:
            if fact.turn is not None and not 1 <= fact.turn <= len(self.turns):
                raise ValueError(f"{self.case_id}.{fact.id}: turn out of range")
        return self

    @property
    def multi_turn(self) -> bool:
        return len(self.turns) > 1


def load_cases(path: Path = DEFAULT_CASES_PATH) -> list[EvalCase]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    cases = [EvalCase.model_validate(item) for item in raw]
    seen: set[str] = set()
    for case in cases:
        if case.case_id in seen:
            raise ValueError(f"duplicate case_id {case.case_id}")
        seen.add(case.case_id)
    return cases
