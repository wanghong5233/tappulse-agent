"""Real-API contract checks (run manually: pytest -m live -s). Needs a filled-in .env."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tapnow_agent.config import Settings, load_settings
from tapnow_agent.llm import LLMError, OpenAIChat
from tapnow_agent.tools.catalog import build_registry

pytestmark = pytest.mark.live

USER_Q = [{"role": "user", "content": "用 run_sql 查一下 users 表有多少行。"}]


@pytest.fixture(scope="module")
def settings() -> Settings:
    try:
        return load_settings()
    except ValueError as exc:
        pytest.skip(f".env is not configured: {exc}")


@pytest.fixture(scope="module")
def tools(db_path: Path):
    reg = build_registry(db_path)
    yield reg.schemas
    reg.close()


def test_plain_chat_works(settings: Settings) -> None:
    resp = OpenAIChat(settings.agent).chat([{"role": "user", "content": "回复“好”字即可"}], [])
    assert resp.content and resp.usage.input_tokens > 0


def test_function_calling_returns_a_parseable_tool_call(settings: Settings, tools) -> None:
    resp = OpenAIChat(settings.agent).chat(USER_Q, tools)
    assert resp.tool_calls, f"model answered without calling a tool: {resp.content!r}"
    call = resp.tool_calls[0]
    assert call.name in {t["function"]["name"] for t in tools}
    json.loads(call.arguments)


def test_parallel_tool_calls_false_yields_at_most_one_call(settings: Settings, tools) -> None:
    ask = [
        {
            "role": "user",
            "content": "请同时查 users 表行数，以及 generation_tasks 表行数，两个互不依赖。",
        }
    ]
    resp = OpenAIChat(settings.agent).chat(ask, tools)
    assert len(resp.tool_calls) <= 1


def test_tool_choice_none_with_tool_history_returns_text(settings: Settings, tools) -> None:
    first = OpenAIChat(settings.agent).chat(USER_Q, tools)
    assert first.tool_calls
    call = first.tool_calls[0]
    history = [
        *USER_Q,
        first.assistant_message(),
        {
            "role": "tool",
            "tool_call_id": call.id,
            "content": '{"ok":true,"data":{"rows":[[9000]]}}',
        },
        {"role": "user", "content": "[系统提示] 现在不能再调用工具，请只基于已有证据作答。"},
    ]
    resp = OpenAIChat(settings.agent).chat(history, tools, tool_choice="none")
    assert not resp.tool_calls and resp.content


def test_seed_parameter_is_accepted(settings: Settings) -> None:
    llm = OpenAIChat(settings.agent, seed=7)
    assert llm.chat([{"role": "user", "content": "说一个颜色"}], []).content


def test_thinking_mode_with_tools_reports_actual_behaviour(settings: Settings, tools) -> None:
    llm = OpenAIChat(settings.agent, enable_thinking=True)
    try:
        resp = llm.chat(USER_Q, tools)
    except LLMError as exc:
        print(f"\n[thinking] rejected: {exc.error_type}: {exc}")
        return
    print(
        f"\n[thinking] accepted; tool_calls={len(resp.tool_calls)} "
        f"reasoning_returned={bool(resp.reasoning)}"
    )
