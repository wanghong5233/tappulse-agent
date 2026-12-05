"""Runner: scripted sessions on the real tools, fake model, resume and crash handling."""

from __future__ import annotations

import json
from pathlib import Path

from fakes import FakeLLM, call, reply
from tapnow_agent.llm import ChatClient
from tapnow_eval.aggregate import read_sessions, score_run
from tapnow_eval.cases import EvalCase, Turn
from tapnow_eval.runner import RunSpec, run_cases

PROMPT = "数据截止 2026-12-01。"


def two_turn_case(case_id: str) -> EvalCase:
    return EvalCase(
        case_id=case_id,
        split="dev",
        category="simple_query",
        clarity="clear",
        intent="runner test",
        tool_budget=3,
        required_tools=[["run_sql"]],
        turns=[Turn(user="一共多少条？", expect=["answer"]), Turn(user="谢谢", expect=["answer"])],
    )


def good_llm() -> ChatClient:
    sql = {"sql": "SELECT COUNT(*) AS n FROM generation_tasks"}
    return FakeLLM(
        [reply(calls=[call("run_sql", sql, "c1")]), reply("见 [S1]。"), reply("不客气。")]
    )


def test_runs_every_case_trial_and_writes_manifest(db_path: Path, tmp_path: Path) -> None:
    spec = RunSpec("rt", tmp_path, trials=2, workers=2, db_path=db_path)
    cases = [two_turn_case("a"), two_turn_case("b")]
    seen: list[str] = []
    records = run_cases(cases, spec, good_llm, on_done=lambda r: seen.append(r["trace_id"]))

    assert len(records) == 4 and len(seen) == 4
    saved = read_sessions(tmp_path / "sessions.jsonl")
    assert {(r["case_id"], r["trial"]) for r in saved} == {("a", 1), ("a", 2), ("b", 1), ("b", 2)}
    assert all(r["status"] == "completed" and r["input_source"] == "case_script" for r in saved)
    assert [t["user_input"] for t in saved[0]["turns"]] == ["一共多少条？", "谢谢"]
    manifest = json.loads((tmp_path / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest["run_config"]["prompt_sha256"] and manifest["tool_schemas"]


def test_resume_skips_completed_and_reruns_crashed(db_path: Path, tmp_path: Path) -> None:
    spec = RunSpec("rt", tmp_path, trials=1, workers=1, db_path=db_path)
    case = two_turn_case("a")

    crashed = run_cases([case], spec, lambda: FakeLLM([]))
    assert [r["status"] for r in crashed] == ["crashed"]

    rerun = run_cases([case], spec, good_llm)
    assert [r["status"] for r in rerun] == ["completed"]
    assert run_cases([case], spec, good_llm) == []

    # scoring keeps the latest record per (case, trial)
    scores = score_run(
        tmp_path / "sessions.jsonl", {"a": case}, {"a": {}}, PROMPT, judge=None, workers=1
    )
    assert len(scores) == 1 and scores[0].status == "completed"
    assert scores[0].s_w is None and scores[0].judge_errors == []
    assert scores[0].dims["D1"].score == 100


def test_runner_refuses_to_mix_different_db_fingerprints(db_path: Path, tmp_path: Path) -> None:
    import pytest

    spec = RunSpec("rt_fp", tmp_path, trials=1, workers=1, db_path=db_path)
    case = two_turn_case("a")
    stale = {
        "trace_id": "rt_fp.a.t1",
        "case_id": "a",
        "trial": 1,
        "status": "completed",
        "run_config": {"data_fingerprint": "0000000000000000"},
    }
    (tmp_path / "sessions.jsonl").write_text(json.dumps(stale) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="data_fingerprint"):
        run_cases([case], spec, good_llm)
