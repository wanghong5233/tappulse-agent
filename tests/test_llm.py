"""Retry and parsing behaviour of the OpenAI-compatible client, with no network."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest

from tapnow_agent.config import ModelEndpoint
from tapnow_agent.llm import LLMError, OpenAIChat

ENDPOINT = ModelEndpoint(base_url="http://localhost/v1", api_key="test-key", model="m")


def status_error(cls: type[openai.APIStatusError], code: int) -> openai.APIStatusError:
    request = httpx.Request("POST", "http://localhost/v1/chat/completions")
    return cls("err", response=httpx.Response(code, request=request), body=None)


def completion(content: str = "ok", tool_calls: Any = None) -> SimpleNamespace:
    message = SimpleNamespace(content=content, tool_calls=tool_calls, reasoning_content="think")
    return SimpleNamespace(
        id="r1",
        model="m",
        choices=[SimpleNamespace(message=message, finish_reason="stop")],
        usage=SimpleNamespace(
            prompt_tokens=11,
            completion_tokens=5,
            prompt_tokens_details=SimpleNamespace(cached_tokens=4),
        ),
    )


class FlakyClient:
    def __init__(self, outcomes: list[Any]) -> None:
        self.outcomes = outcomes
        self.requests: list[dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def make(outcomes: list[Any], sleeps: list[float]) -> tuple[OpenAIChat, FlakyClient]:
    client = FlakyClient(outcomes)
    return OpenAIChat(ENDPOINT, client=client, sleep=sleeps.append), client


def test_retries_rate_limit_with_exponential_backoff_then_succeeds() -> None:
    sleeps: list[float] = []
    llm, client = make(
        [
            status_error(openai.RateLimitError, 429),
            status_error(openai.InternalServerError, 500),
            completion(),
        ],
        sleeps,
    )
    resp = llm.chat([{"role": "user", "content": "hi"}], tools=[])
    assert resp.content == "ok" and resp.retries == 2
    assert sleeps == [1.0, 2.0]
    assert len(client.requests) == 3


def test_gives_up_after_max_retries() -> None:
    sleeps: list[float] = []
    errors = [status_error(openai.InternalServerError, 503) for _ in range(4)]
    llm, client = make(errors, sleeps)
    with pytest.raises(LLMError) as exc:
        llm.chat([], tools=[])
    assert exc.value.retries == 3 and exc.value.error_type == "InternalServerError"
    assert len(client.requests) == 4


def test_client_errors_are_not_retried() -> None:
    sleeps: list[float] = []
    llm, client = make([status_error(openai.BadRequestError, 400)], sleeps)
    with pytest.raises(LLMError) as exc:
        llm.chat([], tools=[])
    assert exc.value.error_type == "BadRequestError" and sleeps == [] and len(client.requests) == 1


def test_request_parameters_and_usage_parsing() -> None:
    llm, client = make([completion()], [])
    tools = [{"type": "function", "function": {"name": "t"}}]
    resp = llm.chat([{"role": "user", "content": "hi"}], tools=tools, tool_choice="none")
    req = client.requests[0]
    assert req["parallel_tool_calls"] is False and req["tool_choice"] == "none"
    assert req["temperature"] == 0.3 and req["seed"] == 20261204
    assert req["extra_body"] == {"enable_thinking": False}
    assert (resp.usage.input_tokens, resp.usage.output_tokens, resp.usage.cached_tokens) == (
        11,
        5,
        4,
    )
    assert resp.reasoning == "think" and resp.response_id == "r1"


def test_no_tool_parameters_when_no_tools() -> None:
    llm, client = make([completion()], [])
    llm.chat([], tools=[])
    assert "tools" not in client.requests[0] and "parallel_tool_calls" not in client.requests[0]
