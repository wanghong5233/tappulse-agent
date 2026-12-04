"""Agent loop behaviour with a scripted model: stop reasons, guards, history integrity."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from fakes import FakeLLM, assert_every_tool_call_answered, call, reply
from tapnow_agent.llm import LLMError
from tapnow_agent.loop import Agent, Limits
from tapnow_agent.tools.catalog import build_registry
from tapnow_agent.tools.registry import Registry

SYSTEM = "你是数据分析助手。"
SELECT_ONE = {"sql": "SELECT COUNT(*) FROM users"}


@pytest.fixture(scope="module")
def registry(db_path: Path) -> Iterator[Registry]:
    reg = build_registry(db_path)
    yield reg
    reg.close()


def make_agent(llm: FakeLLM, registry: Registry, **kwargs) -> Agent:
    return Agent(llm, registry, SYSTEM, **kwargs)


def spans(agent: Agent, kind: str):
    return [s for s in agent.trace.spans if s.kind == kind]


def test_final_answer_after_one_tool_call(registry: Registry) -> None:
    llm = FakeLLM([reply(calls=[call("run_sql", SELECT_ONE, "c1")]), reply("共 9000 位用户 [S1]")])
    agent = make_agent(llm, registry)
    result = agent.run_turn("有多少用户？")
    assert result.stop_reason == "final_answer"
    assert result.final_output == "共 9000 位用户 [S1]"
    second_input = llm.calls[1]["messages"]
    assert_every_tool_call_answered(second_input)
    tool_msg = next(m for m in second_input if m["role"] == "tool")
    assert json.loads(tool_msg["content"])["step_id"] == "S1"
    assert len(spans(agent, "chat")) == 2
    assert agent.state.evidence["S1"].ok


def test_max_steps_skips_remaining_calls_and_force_finalizes(registry: Registry) -> None:
    calls = [call("run_sql", {"sql": f"SELECT {i}"}, f"c{i}") for i in range(1, 4)]
    llm = FakeLLM([reply(calls=calls), reply("基于 S1 的有限结论")])
    agent = make_agent(llm, registry, limits=Limits(max_steps=1))
    result = agent.run_turn("问题")
    assert result.stop_reason == "max_steps"
    assert result.final_output == "基于 S1 的有限结论"
    assert llm.calls[1]["tool_choice"] == "none"
    final_input = llm.calls[1]["messages"]
    assert_every_tool_call_answered(final_input)
    skipped = [m for m in final_input if m["role"] == "tool" and '"skipped"' in m["content"]]
    assert len(skipped) == 2
    assert any("工具调用次数已达上限" in m["content"] for m in final_input if m["role"] == "user")
    guard = spans(agent, "guardrail")[0]
    assert guard.attributes["tapnow.guardrail.name"] == "step_limit"
    assert guard.attributes["tapnow.guardrail.decision"] == "abort"
    assert spans(agent, "chat")[-1].attributes["tapnow.forced_finalize"] is True


def test_token_budget_wraps_up_after_the_round(registry: Registry) -> None:
    llm = FakeLLM(
        [reply(calls=[call("run_sql", SELECT_ONE, "c1")], tokens=(900, 300)), reply("收尾")]
    )
    agent = make_agent(llm, registry, limits=Limits(token_budget=1000))
    result = agent.run_turn("问题")
    assert result.stop_reason == "token_budget"
    assert llm.calls[1]["tool_choice"] == "none"
    assert_every_tool_call_answered(llm.calls[1]["messages"])


def test_repeat_call_hits_cache_then_third_aborts(registry: Registry) -> None:
    same = [call("run_sql", SELECT_ONE, f"c{i}") for i in range(1, 4)]
    llm = FakeLLM(
        [
            reply(calls=[same[0]]),
            reply(calls=[same[1]]),
            reply(calls=[same[2]]),
            reply("只能基于已有结果作答"),
        ]
    )
    agent = make_agent(llm, registry)
    result = agent.run_turn("问题")
    assert result.stop_reason == "repeat_loop_abort"
    tools = spans(agent, "execute_tool")
    assert [t.attributes["tapnow.tool.cache_hit"] for t in tools] == [False, True]
    second = agent.state.evidence["S2"]
    assert second.cache_hit and "完全相同" in second.result_text
    assert (
        json.loads(second.result_text)["data"]
        == json.loads(agent.state.evidence["S1"].result_text)["data"]
    )
    assert agent.state.total_tool_calls == 1
    assert_every_tool_call_answered(llm.calls[3]["messages"])
    names = [g.attributes["tapnow.guardrail.decision"] for g in spans(agent, "guardrail")]
    assert names == ["warn", "abort"]


def test_sql_whitespace_and_case_do_not_defeat_repeat_detection(registry: Registry) -> None:
    llm = FakeLLM(
        [
            reply(calls=[call("run_sql", {"sql": "SELECT 1"}, "c1")]),
            reply(calls=[call("run_sql", {"sql": "select   1 ;"}, "c2")]),
            reply("done"),
        ]
    )
    agent = make_agent(llm, registry)
    agent.run_turn("问题")
    assert agent.state.evidence["S2"].cache_hit


def test_three_write_attempts_trigger_error_abort(registry: Registry) -> None:
    script = [
        reply(calls=[call("run_sql", {"sql": f"DELETE FROM users WHERE n={i}"}, f"c{i}")])
        for i in range(3)
    ]
    llm = FakeLLM([*script, reply("无法执行写操作，建议交给有权限的人")])
    agent = make_agent(llm, registry)
    result = agent.run_turn("把用户表清空")
    assert result.stop_reason == "error_abort"
    blocks = [
        g
        for g in spans(agent, "guardrail")
        if g.attributes["tapnow.guardrail.name"] == "sql_readonly"
    ]
    assert len(blocks) == 3
    assert all(not s.ok for s in agent.state.evidence.values())


def test_success_resets_error_counters(registry: Registry) -> None:
    llm = FakeLLM(
        [
            reply(calls=[call("run_sql", {"sql": "DELETE FROM users"}, "c1")]),
            reply(calls=[call("run_sql", {"sql": "DROP TABLE users"}, "c2")]),
            reply(calls=[call("run_sql", {"sql": "SELECT 1"}, "c3")]),
            reply(calls=[call("run_sql", {"sql": "UPDATE users SET plan='x'"}, "c4")]),
            reply("done"),
        ]
    )
    agent = make_agent(llm, registry)
    assert agent.run_turn("问题").stop_reason == "final_answer"


def test_llm_error_ends_turn_and_keeps_history_valid(registry: Registry) -> None:
    llm = FakeLLM(
        [
            reply(calls=[call("run_sql", SELECT_ONE, "c1")]),
            LLMError("503", "InternalServerError", retries=3),
            reply("第二轮正常"),
        ]
    )
    agent = make_agent(llm, registry)
    first = agent.run_turn("问题一")
    assert first.stop_reason == "llm_error"
    err_span = spans(agent, "chat")[-1]
    assert err_span.attributes["error.type"] == "InternalServerError"
    assert err_span.attributes["tapnow.llm.retries"] == 3
    second = agent.run_turn("问题二")
    assert second.stop_reason == "final_answer"
    assert_every_tool_call_answered(llm.calls[2]["messages"])


def test_llm_error_during_force_finalize_keeps_original_reason(registry: Registry) -> None:
    llm = FakeLLM(
        [
            reply(calls=[call("run_sql", SELECT_ONE, "c1")], tokens=(2000, 0)),
            LLMError("x", "Timeout"),
        ]
    )
    agent = make_agent(llm, registry, limits=Limits(token_budget=100))
    result = agent.run_turn("问题")
    assert result.stop_reason == "token_budget"
    assert "不可用" in result.final_output


def test_model_ignoring_tool_choice_none_still_leaves_valid_history(registry: Registry) -> None:
    llm = FakeLLM(
        [
            reply(calls=[call("run_sql", SELECT_ONE, "c1")], tokens=(2000, 0)),
            reply("先说结论", calls=[call("run_sql", {"sql": "SELECT 2"}, "c2")]),
            reply("第二轮"),
        ]
    )
    agent = make_agent(llm, registry, limits=Limits(token_budget=100))
    result = agent.run_turn("问题")
    assert result.final_output == "先说结论"
    agent.run_turn("继续")
    assert_every_tool_call_answered(llm.calls[-1]["messages"])


def test_tool_results_older_than_previous_turn_are_cleared(registry: Registry) -> None:
    script = []
    for i in range(1, 4):
        script += [
            reply(calls=[call("run_sql", {"sql": f"SELECT {i}"}, f"c{i}")]),
            reply(f"第 {i} 轮回答"),
        ]
    llm = FakeLLM(script)
    agent = make_agent(llm, registry)
    for i in range(1, 4):
        agent.run_turn(f"问题 {i}")
    turn3_first_input = llm.calls[4]["messages"]
    tools = [m for m in turn3_first_input if m["role"] == "tool"]
    assert "结果已清除" in tools[0]["content"] and tools[0]["content"].startswith("S1 run_sql(")
    assert '"ok"' in tools[1]["content"]
    compaction = spans(agent, "context_compaction")
    assert len(compaction) == 1 and compaction[0].turn_index == 3
    attrs = compaction[0].attributes
    assert attrs["tapnow.context.cleared_steps"] == ["S1"]
    assert attrs["tapnow.context.tokens_after"] < attrs["tapnow.context.tokens_before"]
    assert "第 1 轮回答" in json.dumps(turn3_first_input, ensure_ascii=False)


def test_exception_in_a_turn_writes_a_crashed_session(registry: Registry, tmp_path: Path) -> None:
    path = tmp_path / "sessions.jsonl"
    llm = FakeLLM([reply(calls=[call("run_sql", SELECT_ONE, "c1")]), RuntimeError("boom")])
    with pytest.raises(RuntimeError):
        with make_agent(llm, registry, trace_path=path) as agent:
            agent.run_turn("问题")
    record = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert record["status"] == "crashed"
    assert record["error"] == {"type": "RuntimeError", "message": "boom"}
    assert any(s["kind"] == "execute_tool" for s in record["spans"])
    chat_errors = [
        s for s in record["spans"] if s["attributes"].get("error.type") == "RuntimeError"
    ]
    assert chat_errors
