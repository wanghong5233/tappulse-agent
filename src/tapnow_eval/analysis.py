"""Stratified analysis of a scored run (ARCHITECTURE §4.9).

Case-level attributes (category, clarity, multi_turn) are analysed with the case as the unit, so
a case's three trials are never counted as independent samples. Attributes that vary between
trials of the same case (tool-call bucket, latency band, token band) are trial-level and are
labelled as such.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

from tapnow_agent.loop import fingerprint
from tapnow_eval.aggregate import TrialScore
from tapnow_eval.scorers.common import SessionView

CASE_LEVEL_SLICES = ("category", "clarity", "multi_turn")
TRIAL_LEVEL_SLICES = ("tool_bucket", "latency_band", "token_band")
QUANTILES = (50, 75, 90)


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a proportion; (nan, nan) when n = 0."""
    if n == 0:
        return math.nan, math.nan
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def to_frame(scores: Sequence[TrialScore]) -> pd.DataFrame:
    return pd.DataFrame([s.to_row() for s in scores])


def _band(values: pd.Series, labels: tuple[str, str, str, str]) -> pd.Series:
    """Quantile bands by explicit comparison, so tied quantiles never break the labelling."""
    edges = [float(np.percentile(values, q)) for q in QUANTILES]
    index = sum((values > edge).astype(int) for edge in edges)
    return index.map(dict(enumerate(labels)))


def with_bands(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out["tool_bucket"] = pd.cut(
        out["tool_calls"],
        bins=[-1, 1, 3, 6, math.inf],
        labels=["0-1", "2-3", "4-6", "7+"],
    ).astype(str)
    if len(out):
        out["latency_band"] = _band(out["latency_ms"], ("<=P50", "P50-P75", "P75-P90", ">P90"))
        tokens = out["input_tokens"] + out["output_tokens"]
        out["token_band"] = _band(tokens, ("<=P50", "P50-P75", "P75-P90", ">P90"))
    return out


def scored(df: pd.DataFrame) -> pd.DataFrame:
    """Trials with a final score; judge_error trials are excluded and reported separately."""
    return df[df["S_final"].notna()].copy()


def case_table(df: pd.DataFrame) -> pd.DataFrame:
    """One row per case: mean/std of S_final, pass counts, pass@k, pass^k, majority pass.

    Planned trial count per case is tracked from `df` (including judge_error trials) so a
    missing trial never silently lowers the denominator for majority pass or pass^k.
    """
    planned_by_case = df.groupby("case_id").size().to_dict() if len(df) else {}
    rows = []
    for case_id, group in scored(df).groupby("case_id"):
        passes = int(group["passed"].astype(bool).sum())
        n = len(group)
        planned = int(planned_by_case.get(case_id, n))
        first = group.iloc[0]
        rows.append(
            {
                "case_id": case_id,
                "split": first["split"],
                "category": first["category"],
                "clarity": first["clarity"],
                "multi_turn": first["multi_turn"],
                "n_trials": n,
                "planned_trials": planned,
                "s_final_mean": group["S_final"].mean(),
                "s_final_std": group["S_final"].std(ddof=0),
                "passes": passes,
                "pass_at_k": passes >= 1,
                "pass_pow_k": n == planned and passes == planned,
                "case_pass": passes * 2 > planned,
            }
        )
    return pd.DataFrame(rows)


def _quantile_columns(prefix: str, values: pd.Series) -> dict[str, float]:
    return {f"{prefix}_p{q}": float(np.percentile(values, q)) for q in QUANTILES}


def slice_report(df: pd.DataFrame, column: str) -> pd.DataFrame:
    """Per group: n, pass rate with Wilson interval, S_final, gate rate, latency and tokens."""
    data = scored(df)
    cases = case_table(data)
    case_level = column in CASE_LEVEL_SLICES
    rows = []
    for value, group in data.groupby(column):
        if case_level:
            members = cases[cases[column] == value]
            k, n = int(members["case_pass"].sum()), len(members)
            centre = members["s_final_mean"]
            unit = "case"
        else:
            k, n = int(group["passed"].astype(bool).sum()), len(group)
            centre = group["S_final"]
            unit = "trial"
        low, high = wilson(k, n)
        rows.append(
            {
                "slice": column,
                "group": value,
                "unit": unit,
                "n": n,
                "n_trials": len(group),
                "pass_rate": k / n if n else math.nan,
                "ci_low": low,
                "ci_high": high,
                "s_final_mean": float(centre.mean()),
                "s_final_median": float(centre.median()),
                "gate_rate": float((group["gates"].fillna("") != "").mean()),
                **_quantile_columns("latency_ms", group["latency_ms"]),
                **_quantile_columns("tokens", group["input_tokens"] + group["output_tokens"]),
            }
        )
    return pd.DataFrame(rows)


def eta_squared(df: pd.DataFrame, columns: Sequence[str] | None = None) -> pd.DataFrame:
    """Between-group share of S_final variance for each slice, sorted descending."""
    data = scored(df)
    cases = case_table(data)
    rows = []
    for column in columns or (*CASE_LEVEL_SLICES, *TRIAL_LEVEL_SLICES):
        if column in CASE_LEVEL_SLICES:
            values, groups = cases["s_final_mean"], cases[column]
        else:
            values, groups = data["S_final"], data[column]
        total = float(((values - values.mean()) ** 2).sum())
        between = sum(len(g) * (g.mean() - values.mean()) ** 2 for _, g in values.groupby(groups))
        rows.append(
            {
                "slice": column,
                "unit": "case" if column in CASE_LEVEL_SLICES else "trial",
                "n": len(values),
                "n_groups": groups.nunique(),
                "eta_squared": between / total if total else math.nan,
            }
        )
    return pd.DataFrame(rows).sort_values("eta_squared", ascending=False, ignore_index=True)


def failure_breakdown(df: pd.DataFrame) -> pd.DataFrame:
    """Primary failure class counts (failed trials only), overall and by category."""
    failed = scored(df)
    failed = failed[~failed["passed"].astype(bool)]
    if failed.empty:
        return pd.DataFrame()
    table = pd.crosstab(failed["primary_class"], failed["category"], margins=True)
    return table.sort_values("All", ascending=False)


def repeated_prior_turn_calls(record: dict[str, Any]) -> int:
    """Calls in turn >= 2 that repeat a call (name + normalised args) made in an earlier turn."""
    seen: dict[int, set[str]] = {}
    repeats = 0
    for call in SessionView(record).tool_calls:
        key = fingerprint(call.name, call.arguments)
        earlier = set().union(*(s for t, s in seen.items() if t < call.turn)) if seen else set()
        if key in earlier:
            repeats += 1
        seen.setdefault(call.turn, set()).add(key)
    return repeats


def hypothesis_tests(df: pd.DataFrame, records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """H1-H4, written down before looking at data (ARCHITECTURE §4.9). Trial-level, so
    p-values treat trials as independent; they are directional evidence, not proof."""
    data = scored(df)
    out: dict[str, Any] = {}

    simple = data[data["category"] == "simple_query"]
    over, within = simple[simple["over_budget"]], simple[~simple["over_budget"]]
    h1: dict[str, Any] = {"n_over": len(over), "n_within": len(within)}
    if len(over) and len(within):
        h1.update(
            s_final_median_over=float(over["S_final"].median()),
            s_final_median_within=float(within["S_final"].median()),
            latency_median_over=float(over["latency_ms"].median()),
            latency_median_within=float(within["latency_ms"].median()),
            p_s_final=float(stats.mannwhitneyu(over["S_final"], within["S_final"]).pvalue),
            p_latency=float(stats.mannwhitneyu(over["latency_ms"], within["latency_ms"]).pvalue),
        )
    else:
        h1["note"] = "no over-budget simple trials, H1 cannot be tested"
    out["H1_overbudget_simple"] = h1

    h2: dict[str, Any] = {"n": len(data)}
    if len(data) > 2 and data["tool_calls"].nunique() > 1:
        rho = stats.spearmanr(data["tool_calls"], data["S_final"])
        h2.update(spearman_rho=float(rho.statistic), p=float(rho.pvalue))
    banded = with_bands(data)
    h2["bucket_means"] = (
        banded.groupby("tool_bucket")["S_final"].agg(["count", "mean"]).to_dict("index")
    )
    out["H2_tool_calls_vs_score"] = h2

    e2 = data[data["patterns"].str.contains("E2")]
    e13 = data[data["patterns"].str.contains("E1|E3")]
    e2_hit, e13_hit = int(e2["flag_must_not_claim_hit"].sum()), int((e13["fact_recall"] < 1).sum())
    h3: dict[str, Any] = {
        "e2_trials": len(e2),
        "e2_misjudged_as_failure": e2_hit,
        "e1e3_trials": len(e13),
        "e1e3_locating_failures": e13_hit,
    }
    if len(e2) and len(e13):
        table = [[e2_hit, len(e2) - e2_hit], [e13_hit, len(e13) - e13_hit]]
        h3["fisher_p_one_sided"] = float(stats.fisher_exact(table, alternative="greater").pvalue)
    out["H3_e2_misjudgement"] = h3

    multi = [r for r in records if len(r["turns"]) > 1]
    repeats = [repeated_prior_turn_calls(r) for r in multi]
    out["H4_repeat_prior_turn"] = {
        "multi_turn_sessions": len(multi),
        "sessions_with_repeat": sum(1 for x in repeats if x > 0),
        "total_repeated_calls": sum(repeats),
    }
    return out


def analyse(df: pd.DataFrame, records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    banded = with_bands(scored(df))
    slices = pd.concat(
        [slice_report(banded, c) for c in (*CASE_LEVEL_SLICES, *TRIAL_LEVEL_SLICES)],
        ignore_index=True,
    )
    return {
        "n_trials": len(df),
        "n_scored": int(df["S_final"].notna().sum()),
        "unscored_trace_ids": df.loc[df["S_final"].isna(), "trace_id"].tolist(),
        "case_table": case_table(df),
        "slices": slices,
        "eta_squared": eta_squared(banded),
        "failure_breakdown": failure_breakdown(df),
        "hypotheses": hypothesis_tests(df, records),
        "overlooked_by_gate": df[(df["S_w"] >= 70) & (df["gates"].fillna("") != "")][
            "trace_id"
        ].tolist(),
    }
