"""Before/after comparison of two runs, paired by case (ARCHITECTURE §4.10)."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

from tapnow_eval.analysis import case_table

SEED = 20261204
BOOTSTRAP_ROUNDS = 10_000
MATERIAL_DELTA = 5.0


def mcnemar_exact(regressed: int, improved: int) -> float:
    """Two-sided exact McNemar p-value from the discordant pair counts."""
    discordant = regressed + improved
    if discordant == 0:
        return 1.0
    return float(stats.binomtest(min(regressed, improved), discordant, 0.5).pvalue)


def bootstrap_mean_ci(
    deltas: np.ndarray, rounds: int = BOOTSTRAP_ROUNDS, seed: int = SEED
) -> tuple[float, float]:
    """95% percentile interval of the mean, resampling cases (the unit of analysis)."""
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(deltas), size=(rounds, len(deltas)))
    means = deltas[idx].mean(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def stability(cases: pd.DataFrame) -> dict[str, float]:
    return {
        "cases": len(cases),
        "pass_at_k_rate": float(cases["pass_at_k"].mean()),
        "pass_pow_k_rate": float(cases["pass_pow_k"].mean()),
        "mean_within_case_std": float(cases["s_final_std"].mean()),
    }


def paired_compare(
    base: pd.DataFrame,
    new: pd.DataFrame,
    split: str | None = None,
    material_delta: float = MATERIAL_DELTA,
) -> dict[str, Any]:
    """Compare two scored runs on the cases both contain. Per-case means are the unit."""
    left, right = case_table(base), case_table(new)
    if split is not None:
        left, right = left[left["split"] == split], right[right["split"] == split]
    merged = left.merge(right, on="case_id", suffixes=("_base", "_new"))
    if merged.empty:
        raise ValueError("the two runs share no scored cases")

    merged["delta"] = merged["s_final_mean_new"] - merged["s_final_mean_base"]
    deltas = merged["delta"].to_numpy(dtype=float)
    ci_low, ci_high = bootstrap_mean_ci(deltas)
    regressed = int((merged["case_pass_base"] & ~merged["case_pass_new"]).sum())
    improved = int((~merged["case_pass_base"] & merged["case_pass_new"]).sum())

    trials = merged["n_trials_new"].mean()
    noise_floor = float(
        (merged["s_final_std_base"].mean() + merged["s_final_std_new"].mean())
        / 2
        / math.sqrt(trials)
    )
    mean_delta = float(deltas.mean())
    if ci_low > 0 and mean_delta > noise_floor:
        verdict = "improved"
    elif ci_high < 0 and -mean_delta > noise_floor:
        verdict = "regressed"
    else:
        verdict = "no_reliable_change"

    by_category = (
        merged.groupby("category_base")["delta"].agg(["count", "mean"]).rename_axis("category")
    )
    ordered = merged.sort_values("delta")
    return {
        "split": split,
        "n_cases": len(merged),
        "mean_delta": mean_delta,
        "ci95": (ci_low, ci_high),
        "noise_floor": noise_floor,
        "verdict": verdict,
        "pass_flips": {
            "pass_to_fail": regressed,
            "fail_to_pass": improved,
            "mcnemar_p": mcnemar_exact(regressed, improved),
        },
        "by_category": by_category.reset_index(),
        "improved_cases": ordered[ordered["delta"] >= material_delta]["case_id"].tolist()[::-1],
        "regressed_cases": ordered[ordered["delta"] <= -material_delta]["case_id"].tolist(),
        "still_failing_cases": merged[~merged["case_pass_base"] & ~merged["case_pass_new"]][
            "case_id"
        ].tolist(),
        "stability_base": stability(left[left["case_id"].isin(merged["case_id"])]),
        "stability_new": stability(right[right["case_id"].isin(merged["case_id"])]),
        "per_case": merged[
            ["case_id", "category_base", "s_final_mean_base", "s_final_mean_new", "delta"]
        ].rename(columns={"category_base": "category"}),
    }
