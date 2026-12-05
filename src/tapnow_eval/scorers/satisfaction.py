"""D4 satisfaction: Judge C plays the data analyst who asked, without seeing any golden fact."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from tapnow_eval.scorers.common import DimScore

Reaction = Literal["ok", "retry", "give_up"]
REACTION_SCORES: dict[str, float] = {"ok": 100.0, "retry": 50.0, "give_up": 0.0}


class JudgeCResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str
    reaction: Reaction
    next_user_utterance: str


def score_satisfaction(judge: JudgeCResult | None) -> DimScore:
    if judge is None:
        return DimScore(None, "judge_error: Judge C unavailable", {})
    return DimScore(
        REACTION_SCORES[judge.reaction],
        f"reaction={judge.reaction} (simulated): {judge.reason}",
        {
            "reaction": judge.reaction,
            "next_user_utterance": judge.next_user_utterance,
            "is_simulated": True,
            "reason": judge.reason,
        },
    )
