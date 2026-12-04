"""Scripted stand-in for the chat model, used by loop and trace tests."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from typing import Any

from tapnow_agent.llm import LLMResponse, ToolCall, Usage


def call(name: str, arguments: dict[str, Any] | str, call_id: str) -> ToolCall:
    args = arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)
    return ToolCall(id=call_id, name=name, arguments=args)


def reply(
    content: str | None = None,
    calls: list[ToolCall] | None = None,
    tokens: tuple[int, int] = (100, 20),
) -> LLMResponse:
    return LLMResponse(
        content=content,
        tool_calls=calls or [],
        finish_reason="tool_calls" if calls else "stop",
        usage=Usage(input_tokens=tokens[0], output_tokens=tokens[1]),
        model="fake-model",
        response_id="resp-fake",
    )


@dataclass
class FakeLLM:
    """Pops one scripted item per call; an Exception item is raised instead of returned."""

    script: list[LLMResponse | Exception]
    request_params: dict[str, Any] = field(
        default_factory=lambda: {
            "model": "fake-model",
            "temperature": 0.3,
            "seed": 1,
            "enable_thinking": False,
        }
    )
    calls: list[dict[str, Any]] = field(default_factory=list)

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str | None = None,
    ) -> LLMResponse:
        self.calls.append({"messages": copy.deepcopy(messages), "tool_choice": tool_choice})
        if not self.script:
            raise AssertionError("FakeLLM script exhausted: the loop made an unexpected call")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def assert_every_tool_call_answered(messages: list[dict[str, Any]]) -> None:
    """OpenAI-compatible APIs reject a request if any assistant tool_call lacks a tool message."""
    pending: set[str] = set()
    for msg in messages:
        if msg["role"] == "assistant":
            assert not pending, f"unanswered tool_calls before next assistant: {pending}"
            pending = {c["id"] for c in msg.get("tool_calls", [])}
        elif msg["role"] == "tool":
            assert msg["tool_call_id"] in pending, "tool message without matching tool_call"
            pending.discard(msg["tool_call_id"])
        elif msg["role"] == "user":
            assert not pending, f"user message while tool_calls pending: {pending}"
    assert not pending, f"unanswered tool_calls at end: {pending}"
