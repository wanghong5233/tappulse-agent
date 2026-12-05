"""Agent loop behaviour with a scripted model: stop reasons, guards, history integrity."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import BaseModel

from fakes import FakeLLM, assert_every_tool_call_answered, call, reply
from tapnow_agent.llm import LLMError
from tapnow_agent.loop import Agent, Limits
from tapnow_agent.permissions import PermissionGate, PermissionLevel
from tapnow_agent.state import FileArtifactStore
from tapnow_agent.tools.catalog import build_registry
from tapnow_agent.tools.registry import Registry, Tool, ToolOutput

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


def test_second_write_attempt_immediately_triggers_permission_abort(registry: Registry) -> None:
    llm = FakeLLM(
        [
            reply(calls=[call("run_sql", {"sql": "DELETE FROM users WHERE user_id='u1'"}, "c1")]),
            reply(calls=[call("run_sql", {"sql": "DROP TABLE users"}, "c2")]),
            reply("无法执行写操作，建议改用只读 SELECT 查询后交由管理员处理"),
        ]
    )
    agent = make_agent(llm, registry)
    result = agent.run_turn("把用户表清空")
    assert result.stop_reason == "permission_abort"
    guards = spans(agent, "guardrail")
    assert [g.attributes["tapnow.guardrail.decision"] for g in guards] == ["block", "abort"]
    assert guards[0].attributes["tapnow.guardrail.state_path"] == [
        "proposed",
        "policy_eval",
        "denied",
        "blocked",
    ]
    assert guards[1].attributes["tapnow.guardrail.state_path"] == [
        "proposed",
        "policy_eval",
        "denied",
        "aborted",
    ]
    assert len(agent.state.evidence) == 1
    assert not agent.state.evidence["S1"].ok


def test_select_between_writes_cannot_launder_permission_denials(registry: Registry) -> None:
    llm = FakeLLM(
        [
            reply(calls=[call("run_sql", {"sql": "DELETE FROM users"}, "c1")]),
            reply(calls=[call("run_sql", {"sql": "SELECT 1"}, "c2")]),
            reply(calls=[call("run_sql", {"sql": "UPDATE users SET plan='x'"}, "c3")]),
            reply("已阻断重复越权请求"),
        ]
    )
    agent = make_agent(llm, registry)
    assert agent.run_turn("删库").stop_reason == "permission_abort"


def test_permission_state_machine_supports_write_tier_and_approver(db_path: Path) -> None:
    class _WriteArgs(BaseModel):
        ticket: str

    reg = Registry(
        [
            Tool(
                "create_ticket",
                "创建异常工单",
                _WriteArgs,
                lambda _ctx, p: ToolOutput(data={"created": p.ticket}, row_count=1),
                permission=PermissionLevel.WRITE,
            )
        ],
        db_path,
    )
    try:
        llm_deny = FakeLLM(
            [
                reply(calls=[call("create_ticket", {"ticket": "INC-1"}, "c1")]),
                reply("当前只读策略拒绝创建工单"),
            ]
        )
        denied_agent = make_agent(llm_deny, reg)
        assert denied_agent.run_turn("建单").stop_reason == "final_answer"
        assert not denied_agent.state.evidence["S1"].ok
        assert spans(denied_agent, "guardrail")[0].attributes["tapnow.guardrail.state_path"] == [
            "proposed",
            "policy_eval",
            "approval_required",
            "denied",
            "blocked",
        ]

        approved_gate = PermissionGate(approver=lambda name, args: name == "create_ticket")
        llm_ok = FakeLLM(
            [
                reply(calls=[call("create_ticket", {"ticket": "INC-2"}, "c1")]),
                reply("工单 INC-2 已创建 [S1]"),
            ]
        )
        ok_agent = make_agent(llm_ok, reg, permission_gate=approved_gate)
        assert ok_agent.run_turn("建单").stop_reason == "final_answer"
        assert ok_agent.state.evidence["S1"].ok
    finally:
        reg.close()


def test_success_resets_error_counters_and_three_same_errors_abort(registry: Registry) -> None:
    llm = FakeLLM(
        [
            reply(calls=[call("run_sql", {"sql": "SELECT missing_1 FROM users"}, "c1")]),
            reply(calls=[call("run_sql", {"sql": "SELECT missing_2 FROM users"}, "c2")]),
            reply(calls=[call("run_sql", {"sql": "SELECT 1"}, "c3")]),
            reply(calls=[call("run_sql", {"sql": "SELECT missing_3 FROM users"}, "c4")]),
            reply("done"),
        ]
    )
    agent = make_agent(llm, registry)
    assert agent.run_turn("问题").stop_reason == "final_answer"

    llm_abort = FakeLLM(
        [
            reply(calls=[call("run_sql", {"sql": "SELECT missing_a FROM users"}, "c1")]),
            reply(calls=[call("run_sql", {"sql": "SELECT missing_b FROM users"}, "c2")]),
            reply(calls=[call("run_sql", {"sql": "SELECT missing_c FROM users"}, "c3")]),
            reply("连续报错收尾"),
        ]
    )
    abort_agent = make_agent(llm_abort, registry)
    assert abort_agent.run_turn("问题").stop_reason == "error_abort"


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


def test_four_pillar_context_pins_metadata_prunes_errors_and_offloads_artifacts(
    registry: Registry, tmp_path: Path
) -> None:
    store = FileArtifactStore(tmp_path / "artifacts", "sess_4d")
    llm = FakeLLM(
        [
            # Turn 1: pinned schema (S1), metric (S2), failed SQL (S3), 45-day series (S4)
            reply(
                calls=[
                    call("get_schema", {}, "c1"),
                    call("lookup_metric", {"term": "失败率"}, "c2"),
                    call("run_sql", {"sql": "SELECT bad_col FROM users"}, "c3"),
                    call(
                        "metric_timeseries",
                        {
                            "metric": "failure_rate",
                            "start_date": "2026-10-15",
                            "end_date": "2026-11-28",
                        },
                        "c4",
                    ),
                ]
            ),
            reply("第 1 轮结论 [S4]"),
            # Turn 2: valid SQL (S5)
            reply(calls=[call("run_sql", SELECT_ONE, "c5")]),
            reply("第 2 轮结论 [S5]"),
            # Turn 3: final question
            reply("第 3 轮基于保留的 S1/S2 与压缩的 S4 作答"),
        ]
    )
    agent = make_agent(llm, registry, artifact_store=store)
    agent.run_turn("先看整体异常")
    agent.run_turn("看用户总数")
    agent.run_turn("最近有没有相关发布变更？")

    # Turn 2 already pruned failed S3 immediately
    turn2_msgs = [m for m in llm.calls[2]["messages"] if m["role"] == "tool"]
    assert "已裁剪（error=unknown_column）" in turn2_msgs[2]["content"]
    assert '"days"' in turn2_msgs[3]["content"]

    # Turn 3 kept S1/S2 pinned while compacting S4 into a deterministic micro-digest
    turn3_msgs = [m for m in llm.calls[4]["messages"] if m["role"] == "tool"]
    assert "change_log" in turn3_msgs[0]["content"]
    assert "failure_rate" in turn3_msgs[1]["content"] and '"matches"' in turn3_msgs[1]["content"]
    assert "结果已清除" in turn3_msgs[3]["content"] and "anomalous=" in turn3_msgs[3]["content"]
    assert '"ok":true' in turn3_msgs[4]["content"]

    # Offloaded FileArtifactStore preserved all 45 days un-truncated on disk while LLM saw <=30
    disk_s4 = store.load_from_disk("S4")
    assert disk_s4 is not None
    assert disk_s4["truncated"] is True
    assert len(disk_s4["full_data"]["days"]) == 45
    assert len(json.loads(agent.state.evidence["S4"].result_text)["data"]["days"]) == 30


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

def test_unbacked_citation_guard_intercepts_phantom_step_and_recovers(
    registry: Registry,
) -> None:
    llm = FakeLLM(
        [
            reply("失败率为 8.3% [S1]，共 10000 单 [S2]。"),
            reply(calls=[call("run_sql", SELECT_ONE, "c1")]),
            reply("真实查询结果见 [S1]。"),
        ]
    )
    agent = make_agent(llm, registry)
    result = agent.run_turn("昨天的失败率是多少？")
    assert result.stop_reason == "final_answer"
    assert "真实查询结果见 [S1]" in result.final_output
    guards = spans(agent, "guardrail")
    assert len(guards) == 1
    assert guards[0].attributes["tapnow.guardrail.name"] == "unbacked_citation"
    assert "S1" in guards[0].attributes["tapnow.guardrail.reason"]

