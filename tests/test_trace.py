"""Trace contract: derived summaries, parent links, secret scan, manifest."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from fakes import FakeLLM, call, reply
from tapnow_agent.loop import Agent
from tapnow_agent.tools.catalog import build_registry
from tapnow_agent.tools.registry import Registry
from tapnow_agent.trace import (
    SecretLeakError,
    TraceRecorder,
    scan_for_secrets,
    write_manifest,
)


@pytest.fixture(scope="module")
def registry(db_path: Path) -> Iterator[Registry]:
    reg = build_registry(db_path)
    yield reg
    reg.close()


def run_two_turns(registry: Registry, trace_path: Path | None = None) -> dict:
    llm = FakeLLM(
        [
            reply(
                calls=[call("run_sql", {"sql": "SELECT COUNT(*) FROM users"}, "c1")],
                tokens=(120, 30),
            ),
            reply("答复一", tokens=(200, 40)),
            reply(calls=[call("run_sql", {"sql": "DELETE FROM users"}, "c2")], tokens=(210, 20)),
            reply("答复二", tokens=(250, 50)),
        ]
    )
    agent = Agent(
        llm,
        registry,
        "系统提示",
        run_version="t",
        case_id="c01",
        trial=2,
        input_source="case_script",
        trace_path=trace_path,
    )
    with agent:
        agent.run_turn("问题一")
        agent.run_turn("问题二")
    assert agent.record is not None
    return agent.record


def test_summaries_are_recomputable_from_spans(registry: Registry, tmp_path: Path) -> None:
    record = run_two_turns(registry, tmp_path / "sessions.jsonl")
    spans = record["spans"]
    for turn in record["turns"]:
        mine = [s for s in spans if s["turn_index"] == turn["turn_index"]]
        chats = [s for s in mine if s["kind"] == "chat"]
        tools = [s for s in mine if s["kind"] == "execute_tool"]
        m = turn["metrics"]
        assert m["llm_calls"] == len(chats)
        assert m["tool_calls"] == len(tools)
        assert m["tool_errors"] == sum(1 for s in tools if not s["attributes"]["tapnow.tool.ok"])
        assert m["input_tokens"] == sum(s["attributes"]["gen_ai.usage.input_tokens"] for s in chats)
        assert m["output_tokens"] == sum(
            s["attributes"]["gen_ai.usage.output_tokens"] for s in chats
        )
    total = record["metrics"]
    assert total["turns"] == 2
    assert total["input_tokens"] == 120 + 200 + 210 + 250
    assert total["output_tokens"] == 30 + 40 + 20 + 50
    assert total["tool_calls"] == 2 and total["tool_errors"] == 1
    assert total["guardrail_blocks"] == 1


def test_session_header_and_span_links(registry: Registry) -> None:
    record = run_two_turns(registry)
    assert record["trace_id"] == "t.c01.t2"
    assert record["input_source"] == "case_script" and record["status"] == "completed"
    cfg = record["run_config"]
    assert cfg["prompt_sha256"] and cfg["tool_schema_sha256"] and cfg["as_of_date"] == "2026-12-01"
    assert cfg["limits"]["max_tool_steps"] == 10
    ids = {s["span_id"] for s in record["spans"]}
    roots = [s for s in record["spans"] if s["kind"] == "invoke_agent"]
    assert len(roots) == 2 and all(r["parent_span_id"] is None for r in roots)
    for s in record["spans"]:
        if s["parent_span_id"] is not None:
            assert s["parent_span_id"] in ids
    offsets = [s["start_offset_ms"] for s in record["spans"]]
    assert offsets == sorted(offsets)


def test_chat_span_stores_the_full_input_and_tool_span_the_seen_result(registry: Registry) -> None:
    record = run_two_turns(registry)
    chats = [s for s in record["spans"] if s["kind"] == "chat"]
    second = chats[1]["attributes"]["gen_ai.input.messages"]
    assert second[0] == {"role": "system", "content": "系统提示"}
    tool_span = next(s for s in record["spans"] if s["kind"] == "execute_tool")
    tool_msg = next(m for m in second if m["role"] == "tool")
    assert tool_span["attributes"]["gen_ai.tool.call.result"] == tool_msg["content"]
    assert tool_span["attributes"]["tapnow.tool.executed_sql"]


def test_secret_scan_blocks_write_and_leaves_file_untouched(tmp_path: Path) -> None:
    recorder = TraceRecorder(session_id="abc12345", run_version="t", run_config={})
    fake_sk = "sk-" + "abcdefghijklmnopqrstuvwx"
    with recorder.span("invoke_agent", 1, **{"tapnow.user_input": f"key {fake_sk}"}):
        pass
    path = tmp_path / "sessions.jsonl"
    with pytest.raises(SecretLeakError):
        recorder.write(path, "completed")
    assert not path.exists()


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Bearer " + "abcdefgh12345678",
        "sk-" + "ABCDEFGHIJKLMNOP1234",
        "AIza" + "SyA1234567890abcdefghijklmno",
    ],
)
def test_scan_matches_key_like_strings(text: str) -> None:
    with pytest.raises(SecretLeakError):
        scan_for_secrets(text)
    scan_for_secrets("normal text with sk-short and no bearer token")


def test_scan_catches_active_env_api_key_without_standard_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_API_KEY", "dashscope_custom_secret_987654")
    with pytest.raises(SecretLeakError):
        scan_for_secrets("leaked dashscope_custom_secret_987654 in trace")


def test_metrics_separate_executed_tool_calls_from_cache_hits(registry: Registry) -> None:
    same_sql = {"sql": "SELECT COUNT(*) FROM users"}
    llm = FakeLLM(
        [
            reply(calls=[call("run_sql", same_sql, "c1")]),
            reply(calls=[call("run_sql", same_sql, "c2")]),
            reply("共 9000 [S1]"),
        ]
    )
    agent = Agent(llm, registry, "系统提示", run_version="t", case_id="c02", trial=1)
    with agent:
        agent.run_turn("查用户数")
    assert agent.record is not None
    assert agent.record["metrics"]["tool_calls"] == 1
    assert agent.record["metrics"]["cache_hits"] == 1
    assert agent.record["turns"][0]["metrics"]["tool_calls"] == 1
    assert agent.record["turns"][0]["metrics"]["cache_hits"] == 1


def test_manifest_contains_prompt_schemas_and_config(registry: Registry, tmp_path: Path) -> None:
    path = tmp_path / "run" / "run_manifest.json"
    write_manifest(path, "系统提示全文", registry.schemas, {"model": "m"})
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["system_prompt"] == "系统提示全文"
    assert len(data["tool_schemas"]) == 6 and data["run_config"] == {"model": "m"}


def test_code_version_handles_utf8_git_status(monkeypatch: pytest.MonkeyPatch) -> None:
    from tapnow_agent import trace as trace_mod

    calls: list[tuple[str, ...]] = []

    def fake_run(cmd: list[str], **kwargs: object):
        calls.append(tuple(cmd))
        assert kwargs.get("encoding") == "utf-8"

        class Out:
            stdout = " M deliverables/任务一/ai_workflow_log.md\n"

        return Out()

    monkeypatch.setattr(trace_mod.subprocess, "run", fake_run)
    commit, dirty = trace_mod.code_version()
    assert commit and dirty is True

