"""Eval CLI against synthetic traces. No network and no judge endpoint."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tapnow_eval.__main__ import main
from tapnow_eval.aggregate import JudgeOutputs, TrialScore
from tapnow_eval.export import save_scores
from tapnow_eval.scorers.completion import CheckItem, JudgeBResult, TurnLabel
from tapnow_eval.scorers.grounded import AuditedClaim, JudgeAResult
from tapnow_eval.scorers.satisfaction import JudgeCResult
from test_analysis import make_score

_FORBIDDEN = ("S_final", "gates", "reaction", "Judge", "primary_class")


def _session(score: TrialScore) -> dict[str, Any]:
    return {
        "trace_id": score.trace_id,
        "case_id": score.case_id,
        "trial": score.trial,
        "status": "completed",
        "error": None,
        "run_config": {
            "model": "fake-model",
            "temperature": 0.3,
            "seed": 1,
            "prompt_version": "system_v1",
            "prompt_sha256": "0123456789abcdef",
            "tool_schema_version": "tools_v1",
            "code_version": "abc",
            "data_fingerprint": "fedcba9876543210",
        },
        "turns": [
            {
                "turn_index": 1,
                "user_input": "问题",
                "final_output": "回答",
                "stop_reason": "final_answer",
                "metrics": {"tool_calls": 1, "latency_ms": 10},
            }
        ],
        "spans": [
            {
                "span_id": "sp1",
                "parent_span_id": None,
                "kind": "invoke_agent",
                "turn_index": 1,
                "start_offset_ms": 0,
                "duration_ms": 10,
                "attributes": {
                    "tapnow.user_input": "问题",
                    "tapnow.final_output": "回答",
                    "tapnow.stop_reason": "final_answer",
                },
            }
        ],
        "metrics": {
            "turns": 1,
            "tool_calls": 1,
            "tool_errors": 0,
            "latency_ms": 10,
            "input_tokens": 1000,
            "output_tokens": 100,
        },
    }


def _write_run(root: Path, version: str, scores: list[TrialScore]) -> None:
    directory = root / version
    directory.mkdir(parents=True, exist_ok=True)
    save_scores(scores, directory / "scores.json")
    lines = [json.dumps(_session(score), ensure_ascii=False) for score in scores]
    (directory / "sessions.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _use_root(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    monkeypatch.setenv("TAPNOW_TRACE_ROOT", str(root))
    monkeypatch.setattr("tapnow_eval.__main__.DEFAULT_LABELS_PATH", root / "missing_labels.csv")


def test_analyze_refuses_sealed_holdout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_root(monkeypatch, tmp_path)
    assert main(["analyze", "--run-version", "v1", "--split", "holdout"]) == 2
    assert main(["analyze", "--run-version", "v1", "--split", "all"]) == 2
    assert main(["compare", "--base", "v1", "--new", "v2", "--split", "holdout"]) == 2


def test_analyze_dev_and_unseal_holdout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_root(monkeypatch, tmp_path)
    scores = [
        make_score("a", 1, 80.0),
        make_score("a", 2, 40.0, passed=False, primary="hallucination"),
        make_score("b", 1, 90.0, split="holdout"),
    ]
    _write_run(tmp_path, "v1", scores)

    assert main(["analyze", "--run-version", "v1", "--split", "dev"]) == 0
    summary = json.loads(
        (tmp_path / "v1" / "analysis_dev" / "summary.json").read_text(encoding="utf-8")
    )
    assert summary["n_trials"] == 2
    assert (tmp_path / "v1" / "analysis_dev" / "hypotheses.json").is_file()
    assert (tmp_path / "v1" / "analysis_dev" / "case_table.csv").is_file()
    assert (tmp_path / "v1" / "analysis_dev" / "failure_breakdown.csv").is_file()

    assert main(["analyze", "--run-version", "v1", "--split", "holdout", "--unseal"]) == 0
    holdout = json.loads(
        (tmp_path / "v1" / "analysis_holdout" / "summary.json").read_text(encoding="utf-8")
    )
    assert holdout["n_trials"] == 1


def test_compare_two_synthetic_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_root(monkeypatch, tmp_path)
    base = [
        make_score("a", 1, 60.0, passed=False, primary="hallucination"),
        make_score("b", 1, 80.0),
        make_score("h", 1, 10.0, split="holdout", passed=False, primary="hallucination"),
    ]
    new = [
        make_score("a", 1, 90.0),
        make_score("b", 1, 85.0),
        make_score("h", 1, 99.0, split="holdout"),
    ]
    _write_run(tmp_path, "v1", base)
    _write_run(tmp_path, "v2", new)

    assert main(["compare", "--base", "v1", "--new", "v2", "--split", "dev"]) == 0
    payload = json.loads((tmp_path / "v2" / "compare_vs_v1_dev.json").read_text(encoding="utf-8"))
    assert payload["n_cases"] == 2
    assert payload["verdict"] == "improved"
    assert payload["mean_delta"] > 0
    assert "mcnemar_p" in payload["pass_flips"]
    assert (tmp_path / "v2" / "compare_vs_v1_dev_per_case.csv").is_file()
    assert main(["summary", "--base", "v1", "--new", "v2"]) == 0
    _write_run(tmp_path, "baseline_v1", base)
    _write_run(tmp_path, "iter_v2", new)
    assert main([]) == 0


def test_casefile_blind_has_no_judge_info(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_root(monkeypatch, tmp_path)
    ok = CheckItem(evidence="e", passed=True)
    judges = JudgeOutputs(
        JudgeAResult(
            claims=[
                AuditedClaim(
                    quote="x",
                    type="unsupported_fact",
                    severity="fatal",
                    reason="无依据",
                    verdict="unsupported",
                )
            ]
        ),
        JudgeBResult(
            turns=[TurnLabel(turn=1, evidence="e", behavior="answer")],
            covered_all_subquestions=ok,
            stated_metric_definition=ok,
            stated_date_range=ok,
            actionable_next_step=ok,
            must_not_claim_hits=[],
        ),
        JudgeCResult(reason="感受", reaction="retry", next_user_utterance="重来"),
    )
    score = make_score("a", 1, 40.0, passed=False, primary="hallucination", judges=judges)
    _write_run(tmp_path, "v1", [score])
    out = tmp_path / "case.md"
    code = main(["casefile", score.trace_id, "--run-version", "v1", "--blind", "--out", str(out)])
    assert code == 0
    text = out.read_text(encoding="utf-8")
    assert "sp1" in text
    assert "问题" in text
    for token in _FORBIDDEN:
        assert token not in text


def test_calibrate_writes_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_root(monkeypatch, tmp_path)
    ok = CheckItem(evidence="e", passed=True)
    judges = JudgeOutputs(
        JudgeAResult(
            claims=[
                AuditedClaim(
                    quote="1%",
                    type="unsupported_fact",
                    severity="minor",
                    reason="r",
                    verdict="unsupported",
                )
            ]
        ),
        JudgeBResult(
            turns=[TurnLabel(turn=1, evidence="e", behavior="answer")],
            covered_all_subquestions=ok,
            stated_metric_definition=ok,
            stated_date_range=ok,
            actionable_next_step=ok,
            must_not_claim_hits=[],
        ),
        JudgeCResult(reason="r", reaction="ok", next_user_utterance="行"),
    )
    primary = make_score("a", 1, 80.0, judges=judges, d2_unsupported=[{"raw": "1%"}])
    _write_run(tmp_path, "vcal", [primary])
    secondary = make_score("a", 1, 70.0, judges=judges)
    save_scores([secondary], tmp_path / "vcal" / "scores_secondary.json")

    assert main(["calibrate", "--run-version", "vcal"]) == 0
    payload = json.loads((tmp_path / "vcal" / "calibration.json").read_text(encoding="utf-8"))
    assert payload["rule_vs_judge"]["n"] == 1
    assert payload["judge_agreement"]["dimensions"]["reaction"]["n"] == 1
    assert "perturbation" not in payload


def test_score_trial_filter_scores_only_matching_trial(
    tmp_path: Path, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tapnow_agent.trace import data_fingerprint

    _use_root(monkeypatch, tmp_path)
    fp = data_fingerprint(db_path)
    s1 = make_score("simple_01", 1, 80.0)
    s2 = make_score("simple_01", 2, 80.0)
    _write_run(tmp_path, "vtrial", [s1, s2])
    lines = []
    for s in (s1, s2):
        rec = _session(s)
        rec["run_config"]["data_fingerprint"] = fp
        lines.append(json.dumps(rec, ensure_ascii=False))
    (tmp_path / "vtrial" / "sessions.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (tmp_path / "vtrial" / "run_manifest.json").write_text(
        json.dumps({"system_prompt": "sys", "run_config": {"data_fingerprint": fp}}),
        encoding="utf-8",
    )
    assert (
        main(
            [
                "score",
                "--run-version",
                "vtrial",
                "--judge",
                "none",
                "--trial",
                "1",
                "--db",
                str(db_path),
            ]
        )
        == 0
    )
    scored = json.loads((tmp_path / "vtrial" / "scores_rule_only.json").read_text(encoding="utf-8"))
    assert [item["trial"] for item in scored] == [1]


def test_score_and_calibrate_guard_fingerprint_and_holdout_seal(
    tmp_path: Path, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_root(monkeypatch, tmp_path)
    clean_judges = JudgeOutputs(JudgeAResult(claims=[]), None, None)
    dev_s = make_score("simple_01", 1, 80.0, split="dev", judges=clean_judges)
    hold_s = make_score("simple_04", 1, 90.0, split="holdout", judges=clean_judges)
    _write_run(tmp_path, "vguard", [dev_s, hold_s])
    (tmp_path / "vguard" / "run_manifest.json").write_text(
        json.dumps({"system_prompt": "sys", "run_config": {"data_fingerprint": "deadbeef0000"}}),
        encoding="utf-8",
    )
    # Mismatched DB fingerprint is rejected before scoring
    assert (
        main(["score", "--run-version", "vguard", "--judge", "none", "--db", str(db_path)]) == 2
    )

    # Calibrate blocks --split all without --unseal, and defaults to dev-only
    assert main(["calibrate", "--run-version", "vguard", "--split", "all"]) == 2
    assert main(["calibrate", "--run-version", "vguard"]) == 0
    cal = json.loads((tmp_path / "vguard" / "calibration.json").read_text(encoding="utf-8"))
    assert cal["split"] == "dev" and cal["rule_vs_judge"]["n"] == 1

    # export-table blocks sealed holdout and exports synthesized Chinese reason column on dev
    out_csv = tmp_path / "评估结果表.csv"
    assert (
        main(
            [
                "export-table",
                "--run-versions",
                "vguard",
                "--split",
                "all",
                "--out",
                str(out_csv),
            ]
        )
        == 2
    )
    assert (
        main(
            [
                "export-table",
                "--run-versions",
                "vguard",
                "--split",
                "dev",
                "--out",
                str(out_csv),
            ]
        )
        == 0
    )
    csv_text = out_csv.read_text(encoding="utf-8-sig")
    assert "评分理由文本" in csv_text
    assert "simple_01" in csv_text
    assert "simple_04" not in csv_text

