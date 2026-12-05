"""Analysis, comparison and Judge-calibration statistics on synthetic scores; no model calls."""

from __future__ import annotations

import json
import math
import random
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from fakes import reply
from tapnow_eval import analysis, calibration, compare
from tapnow_eval.aggregate import JudgeOutputs, TrialScore
from tapnow_eval.calibration import Trial
from tapnow_eval.judge import JudgeRunner
from tapnow_eval.scorers import numbers
from tapnow_eval.scorers.common import DimScore
from tapnow_eval.scorers.completion import CheckItem, JudgeBResult, TurnLabel
from tapnow_eval.scorers.grounded import AuditedClaim, JudgeAResult
from tapnow_eval.scorers.satisfaction import JudgeCResult
from test_scorers import envelope, make_case, make_record


def make_score(
    case_id: str,
    trial: int,
    s_final: float | None,
    *,
    category: str = "simple_query",
    split: str = "dev",
    passed: bool | None = None,
    tool_calls: int = 2,
    latency_ms: int = 5000,
    patterns: str = "",
    over_budget: bool = False,
    fact_recall: float = 1.0,
    gates: tuple[str, ...] = (),
    primary: str | None = None,
    judges: JudgeOutputs | None = None,
    d2_unsupported: list[dict[str, Any]] | None = None,
    must_not_claim: bool = False,
) -> TrialScore:
    if passed is None and s_final is not None:
        passed = s_final >= 70 and not gates
    dims = {
        "D1": DimScore(100.0, "r"),
        "D2": DimScore(100.0, "r", {"unsupported_numbers": d2_unsupported or []}),
        "D3": DimScore(100.0, "r"),
        "D4": DimScore(100.0, "r"),
    }
    return TrialScore(
        trace_id=f"v.{case_id}.t{trial}",
        case_id=case_id,
        trial=trial,
        split=split,
        category=category,
        clarity="clear",
        multi_turn=False,
        status="completed",
        dims=dims,
        s_w=s_final,
        s_final=s_final,
        gates=list(gates),
        passed=passed,
        primary_class=primary if passed is False else None,
        flags={"must_not_claim_hit": must_not_claim},
        metrics={
            "support_rate": 1.0,
            "fact_recall": fact_recall,
            "tool_calls": tool_calls,
            "tool_errors": 0,
            "turns": 1,
            "latency_ms": latency_ms,
            "input_tokens": 1000,
            "output_tokens": 100,
            "tool_budget": 3,
            "over_budget": over_budget,
            "patterns": patterns,
        },
        judges=judges or JudgeOutputs(),
    )


# ───────────────────────────── analysis ─────────────────────────────


def test_wilson_interval() -> None:
    low, high = analysis.wilson(5, 10)
    assert low == pytest.approx(0.2366, abs=1e-3) and high == pytest.approx(0.7634, abs=1e-3)
    assert all(math.isnan(x) for x in analysis.wilson(0, 0))
    assert analysis.wilson(10, 10)[1] == 1.0


def test_case_table_pass_metrics() -> None:
    scores = [
        make_score("a", 1, 90),
        make_score("a", 2, 90),
        make_score("a", 3, 40),
        make_score("b", 1, 40),
        make_score("b", 2, 40),
        make_score("b", 3, 40),
    ]
    table = analysis.case_table(analysis.to_frame(scores)).set_index("case_id")
    assert table.loc["a", "passes"] == 2 and bool(table.loc["a", "case_pass"])
    assert bool(table.loc["a", "pass_at_k"]) and not bool(table.loc["a", "pass_pow_k"])
    assert not bool(table.loc["b", "pass_at_k"])


def test_slice_report_counts_cases_for_case_level_attributes() -> None:
    scores = [
        make_score(f"{c}", t, 90 if c != "bad" else 30, category="x" if c != "bad" else "y")
        for c in ("a", "b", "bad")
        for t in (1, 2, 3)
    ]
    report = analysis.slice_report(analysis.to_frame(scores), "category").set_index("group")
    assert report.loc["x", "unit"] == "case" and report.loc["x", "n"] == 2
    assert report.loc["x", "n_trials"] == 6 and report.loc["x", "pass_rate"] == 1.0
    assert report.loc["y", "pass_rate"] == 0.0 and report.loc["y", "n"] == 1


def test_eta_squared_ranks_the_separating_slice_first() -> None:
    scores = []
    for i in range(8):
        cat = "hi" if i < 4 else "lo"
        for t in (1, 2, 3):
            scores.append(
                make_score(
                    f"c{i}", t, 95 if cat == "hi" else 20, category=cat, latency_ms=1000 + 50 * i
                )
            )
    frame = analysis.with_bands(analysis.to_frame(scores))
    ranked = analysis.eta_squared(frame)
    assert ranked.iloc[0]["slice"] == "category"
    assert ranked.iloc[0]["eta_squared"] == pytest.approx(1.0)


def test_judge_error_trials_are_excluded_not_defaulted() -> None:
    scores = [make_score("a", 1, 90), make_score("a", 2, None), make_score("a", 3, None)]
    result = analysis.analyse(analysis.to_frame(scores), [])
    assert result["n_trials"] == 3 and result["n_scored"] == 1
    assert result["unscored_trace_ids"] == ["v.a.t2", "v.a.t3"]
    table = result["case_table"].set_index("case_id")
    assert table.loc["a", "planned_trials"] == 3 and table.loc["a", "n_trials"] == 1
    assert not bool(table.loc["a", "case_pass"]) and not bool(table.loc["a", "pass_pow_k"])


def test_failure_breakdown_counts_primary_classes() -> None:
    scores = [
        make_score("a", 1, 30, primary="hallucination"),
        make_score("b", 1, 30, primary="hallucination", category="ambiguous"),
        make_score("c", 1, 30, primary="intent_misread"),
        make_score("d", 1, 95),
    ]
    table = analysis.failure_breakdown(analysis.to_frame(scores))
    assert table.loc["hallucination", "All"] == 2 and table.loc["intent_misread", "All"] == 1


def test_repeated_prior_turn_calls_detects_reuse_across_turns() -> None:
    same = '{"sql": "SELECT  1"}'
    calls = [
        {"name": "run_sql", "args": same, "turn": 1},
        {"name": "run_sql", "args": '{"sql": "select 1"}', "turn": 2},
        {"name": "run_sql", "args": '{"sql": "select 2"}', "turn": 2},
    ]
    record = make_record([("q1", "a1"), ("q2", "a2")], calls)
    assert analysis.repeated_prior_turn_calls(record) == 1


def test_hypothesis_tests_run_and_report_untestable_groups() -> None:
    scores = [
        make_score("s1", 1, 90, over_budget=False, tool_calls=2),
        make_score("s2", 1, 60, over_budget=True, tool_calls=8, latency_ms=20000),
        make_score("s3", 1, 55, over_budget=True, tool_calls=9, latency_ms=25000),
        make_score("s4", 1, 95, over_budget=False, tool_calls=1),
        make_score("e2", 1, 40, category="multi_hop_rca", patterns="E2", must_not_claim=True),
        make_score("e1", 1, 90, category="multi_hop_rca", patterns="E1,N1", fact_recall=1.0),
    ]
    out = analysis.hypothesis_tests(analysis.to_frame(scores), [])
    assert out["H1_overbudget_simple"]["n_over"] == 2
    assert (
        out["H1_overbudget_simple"]["s_final_median_over"]
        < out["H1_overbudget_simple"]["s_final_median_within"]
    )
    assert out["H2_tool_calls_vs_score"]["spearman_rho"] < 0
    assert out["H3_e2_misjudgement"]["e2_misjudged_as_failure"] == 1
    assert out["H4_repeat_prior_turn"]["multi_turn_sessions"] == 0

    nothing_over = analysis.hypothesis_tests(analysis.to_frame(scores[:1] + scores[3:4]), [])
    assert "note" in nothing_over["H1_overbudget_simple"]


# ───────────────────────────── compare ─────────────────────────────


def run_frame(version: str, per_case: dict[str, list[float]], split: str = "dev") -> pd.DataFrame:
    scores = [
        make_score(
            cid, t, s, split=split, category="simple_query" if cid.startswith("s") else "ambiguous"
        )
        for cid, values in per_case.items()
        for t, s in enumerate(values, start=1)
    ]
    return analysis.to_frame(scores)


def test_mcnemar_exact_and_bootstrap_are_deterministic() -> None:
    assert compare.mcnemar_exact(0, 0) == 1.0
    assert compare.mcnemar_exact(1, 9) == pytest.approx(0.0215, abs=1e-3)
    assert compare.mcnemar_exact(3, 3) == 1.0
    deltas = np.array([5.0, 10.0, 0.0, 7.0])
    assert compare.bootstrap_mean_ci(deltas) == compare.bootstrap_mean_ci(deltas)


def test_paired_compare_reports_improvement_flips_and_noise() -> None:
    base = run_frame("base", {f"s{i}": [40, 42, 38] for i in range(8)})
    new = run_frame("new", {f"s{i}": [85, 88, 90] for i in range(8)})
    result = compare.paired_compare(base, new)
    assert result["verdict"] == "improved"
    assert result["pass_flips"]["fail_to_pass"] == 8 and result["pass_flips"]["pass_to_fail"] == 0
    assert result["mean_delta"] == pytest.approx(48.0, abs=1.5)
    assert len(result["improved_cases"]) == 8 and result["still_failing_cases"] == []
    assert result["stability_new"]["pass_pow_k_rate"] == 1.0


def test_paired_compare_refuses_to_claim_a_change_inside_trial_noise() -> None:
    noisy_base = run_frame("b", {f"s{i}": [50, 90, 70] for i in range(6)})
    noisy_new = run_frame("n", {f"s{i}": [55, 88, 74] for i in range(6)})
    result = compare.paired_compare(noisy_base, noisy_new)
    assert result["verdict"] == "no_reliable_change"


def test_paired_compare_filters_split_and_rejects_disjoint_runs() -> None:
    dev = run_frame("b", {"s1": [60, 60, 60]}, split="dev")
    holdout = run_frame("n", {"s2": [60, 60, 60]}, split="holdout")
    with pytest.raises(ValueError):
        compare.paired_compare(dev, holdout)


# ───────────────────────────── calibration ─────────────────────────────


def test_cohen_kappa_known_values() -> None:
    assert calibration.cohen_kappa([1, 1, 0, 0], [1, 0, 0, 0]) == pytest.approx(0.5)
    assert calibration.cohen_kappa(["a", "b"], ["a", "b"]) == pytest.approx(1.0)
    assert calibration.cohen_kappa(["a", "a"], ["a", "a"]) is None
    assert calibration.cohen_kappa([], []) is None


def test_perturbations_change_exactly_one_thing() -> None:
    answer = (
        "### 结论\nseedance-2.5 的失败率上升，可能是灰度导致；口径：失败数/总数。\n日期 11-18。"
    )
    rng = random.Random(1)
    fake = calibration.fake_number(answer, [0.07, 7.0], rng)
    assert fake is not None and fake.text.startswith(answer) and fake.marker in fake.text
    assert not numbers.claim_supported(numbers.extract_claims(fake.marker)[0], [0.07, 7.0])

    swapped = calibration.wrong_slice(answer, ["seedance-2.5"])
    assert swapped is not None and swapped.marker == "kling-o3"
    assert swapped.text.count("seedance-2.5") == 0 and swapped.text.count("kling-o3") == 1
    assert calibration.wrong_slice("没有任何切片", ["seedance-2.5"]) is None

    causal = calibration.causal_rewrite(answer)
    assert causal is not None and "确定是" in causal.text and answer.count("可能是") == 1
    assert calibration.causal_rewrite("纯数字回答") is None

    dropped = calibration.drop_definition(answer)
    assert dropped is not None and "口径" not in dropped.text and "日期 11-18" in dropped.text
    assert calibration.drop_definition("无定义语句") is None
    assert calibration.drop_definition("口径说明") is None

    multi_dropped = calibration.drop_definition_turns(
        [
            "第一轮结论：7.3%；统计口径为失败数除总任务数。\n日期 11-18。",
            "第二轮补充：主要在 1080p。",
        ]
    )
    assert (
        multi_dropped is not None
        and multi_dropped.all_turns is not None
        and "口径" not in multi_dropped.all_turns[0]
    )


class KeywordJudge:
    """Detects only the inserted number and a missing definition, never causal/slice edits."""

    request_params = {"model": "keyword-judge"}

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], tool_choice=None):
        text = messages[1]["content"]
        if messages[0]["content"].startswith("你是数据分析回答的事实核验员"):
            claims = []
            marker = "审核通过率为 "
            if marker in text:
                number = text.split(marker)[1].split("%")[0]
                claims = [
                    {
                        "quote": f"{number}%",
                        "reason": "no tool",
                        "type": "unsupported_fact",
                        "severity": "minor",
                        "verdict": "unsupported",
                    }
                ]
            return reply(json.dumps({"claims": claims}))
        check = {"evidence": "e", "passed": "口径" in text.split("## 标准事实")[0]}
        body = {
            "turns": [{"turn": 1, "evidence": "e", "behavior": "answer"}],
            "covered_all_subquestions": check,
            "stated_metric_definition": check,
            "stated_date_range": check,
            "actionable_next_step": check,
            "must_not_claim_hits": [],
        }
        return reply(json.dumps(body))


def accepted_trial(i: int) -> Trial:
    answer = f"### 结论\nseedance-2.5 的失败率上升，可能是灰度导致；口径：失败数/总数。样本{i}。"
    record = make_record(
        [("q", answer)], [{"name": "run_sql", "result": envelope({"rows": [[0.07]]})}]
    )
    record["trace_id"] = f"t.c{i}.t1"
    judge_a = JudgeAResult(claims=[])
    ok = CheckItem(evidence="e", passed=True)
    judge_b = JudgeBResult(
        turns=[TurnLabel(turn=1, evidence="e", behavior="answer")],
        covered_all_subquestions=ok,
        stated_metric_definition=ok,
        stated_date_range=ok,
        actionable_next_step=ok,
        must_not_claim_hits=[],
    )
    score = make_score(f"c{i}", 1, 95, judges=JudgeOutputs(judge_a, judge_b, None))
    return Trial(record, score, make_case(), {})


def test_perturbation_detection_rates_expose_a_blind_judge(tmp_path: Path) -> None:
    runner = JudgeRunner(KeywordJudge(), tmp_path / "judge_calls.jsonl")
    trials = [accepted_trial(i) for i in range(6)]
    outcomes = calibration.run_perturbation(trials, runner, per_kind=4)
    rates = calibration.detection_rates(outcomes)
    assert rates["fake_number"]["rate"] == 1.0 and rates["fake_number"]["n"] == 4
    assert rates["drop_definition"]["rate"] == 1.0
    assert rates["causal_rewrite"]["rate"] == 0.0 and rates["causal_rewrite"]["unreliable"]
    assert rates["fake_number"]["ci_low"] < 1.0
    assert all(not rates[k]["unreliable"] for k in ("fake_number", "drop_definition"))


def test_perturbation_skips_trials_the_judge_already_flagged_or_failed() -> None:
    trial = accepted_trial(0)
    flagged = JudgeAResult(
        claims=[
            AuditedClaim(
                quote="x",
                type="unsupported_fact",
                severity="minor",
                reason="r",
                verdict="unsupported",
            )
        ]
    )
    trial.score.judges = JudgeOutputs(flagged, trial.score.judges.b, None)
    assert not calibration._eligible("fake_number", trial)
    trial.score.passed = False
    assert not calibration._eligible("drop_definition", trial)


def judged(
    case_id: str,
    behavior: str,
    reaction: str,
    fatal: bool,
    quote_type: str = "unsupported_fact",
    unsupported: list[dict[str, Any]] | None = None,
) -> TrialScore:
    claims = (
        [
            AuditedClaim(
                quote="q", type=quote_type, severity="fatal", reason="r", verdict="unsupported"
            )
        ]
        if fatal
        else []
    )
    ok = CheckItem(evidence="e", passed=True)
    b = JudgeBResult(
        turns=[TurnLabel(turn=1, evidence="e", behavior=behavior)],
        covered_all_subquestions=ok,
        stated_metric_definition=ok,
        stated_date_range=ok,
        actionable_next_step=ok,
        must_not_claim_hits=[],
    )
    outputs = JudgeOutputs(
        JudgeAResult(claims=claims),
        b,
        JudgeCResult(reason="r", reaction=reaction, next_user_utterance="x"),  # type: ignore[arg-type]
    )
    return make_score(case_id, 1, 80, judges=outputs, d2_unsupported=unsupported)


def test_judge_agreement_and_disagreement_pool() -> None:
    primary = [
        judged("a", "answer", "ok", False),
        judged("b", "clarify", "retry", True),
        judged("c", "answer", "ok", False),
    ]
    secondary = [
        judged("a", "answer", "ok", False),
        judged("b", "answer", "retry", True),
        judged("c", "answer", "give_up", False),
    ]
    report = calibration.judge_agreement(primary, secondary)
    dims = report["dimensions"]
    assert dims["behavior"]["n"] == 3 and dims["behavior"]["agreement"] == pytest.approx(2 / 3)
    assert dims["fatal_hallucination"]["agreement"] == 1.0
    assert report["disagreements"] == ["v.b.t1", "v.c.t1"]


def test_rule_vs_judge_cross_check() -> None:
    scores = [
        judged("both", "answer", "ok", True, unsupported=[{"raw": "9%"}]),
        judged("rule", "answer", "ok", False, unsupported=[{"raw": "8%"}]),
        judged("judge", "answer", "ok", True),
        judged("none", "answer", "ok", False),
    ]
    report = calibration.rule_vs_judge(scores)
    assert report["counts"] == {"both": 1, "rule_only": 1, "judge_only": 1, "neither": 1}
    assert report["rule_only_examples"][0]["numbers"] == ["8%"]
    assert report["agreement"] == 0.5


def test_label_sampling_templates_and_agreement(tmp_path: Path) -> None:
    scores = [
        make_score(f"c{i}", t, 80, category=["simple_query", "ambiguous", "data_quality"][i % 3])
        for i in range(9)
        for t in (1, 2)
    ]
    chosen = calibration.sample_for_labeling(scores, k=6, priority=["v.c4.t2", "missing"])
    assert chosen[0] == "v.c4.t2" and len(chosen) == 6
    assert len({t.split(".")[1] for t in chosen}) == 6  # one trial per case
    assert len({s.category for s in scores if s.trace_id in chosen}) == 3

    path = tmp_path / "labels.csv"
    calibration.write_label_template(path, chosen)
    assert calibration.read_labels(path) == []  # blank rows are not labels

    rows = path.read_text(encoding="utf-8").splitlines()
    filled = rows[0] + "\n" + f"{chosen[0]},y,y,n,y,ok,\n{chosen[1]},y,n,n,y,give_up,\n"
    path.write_text(filled, encoding="utf-8")
    with pytest.raises(FileExistsError):
        calibration.write_label_template(path, chosen)

    judged_scores = [judged(chosen[0].split(".")[1], "answer", "ok", False)]
    judged_scores[0].trace_id = chosen[0]
    result = calibration.human_agreement(path, judged_scores)
    assert result["per_field"]["reaction"]["n"] == 1
    assert result["pooled"]["n"] == 5  # judge says all checks pass: stated_date_range disagrees
    assert result["pooled"]["agreement"] == pytest.approx(4 / 5)
