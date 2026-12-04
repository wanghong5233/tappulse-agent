"""OpenAI-compatible chat client: retries, usage and a minimal response type."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import openai

from tapnow_agent.config import LLM_MAX_RETRIES, LLM_SEED, TEMPERATURE, ModelEndpoint

_BACKOFF_BASE_S = 1.0
_RETRYABLE = (
    openai.RateLimitError,
    openai.APITimeoutError,
    openai.APIConnectionError,
    openai.InternalServerError,
)


class LLMError(RuntimeError):
    """The model call failed for good (non-retryable, or retries exhausted)."""

    def __init__(self, message: str, error_type: str, retries: int = 0) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.retries = retries


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int | None = None


@dataclass(frozen=True)
class LLMResponse:
    content: str | None
    tool_calls: list[ToolCall]
    finish_reason: str | None
    usage: Usage
    model: str | None = None
    response_id: str | None = None
    reasoning: str | None = None
    retries: int = 0
    latency_ms: int = 0

    def assistant_message(self) -> dict[str, Any]:
        """The message appended to the conversation history."""
        msg: dict[str, Any] = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            msg["tool_calls"] = [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": c.arguments},
                }
                for c in self.tool_calls
            ]
        return msg


class ChatClient(Protocol):
    request_params: dict[str, Any]

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str | None = None,
    ) -> LLMResponse: ...


@dataclass
class OpenAIChat:
    """Chat Completions client for any OpenAI-compatible endpoint (DashScope by default)."""

    endpoint: ModelEndpoint
    temperature: float = TEMPERATURE
    seed: int = LLM_SEED
    enable_thinking: bool = False
    max_retries: int = LLM_MAX_RETRIES
    timeout_s: float = 120.0
    sleep: Callable[[float], None] = time.sleep
    client: Any = None
    request_params: dict[str, Any] = field(init=False)

    def __post_init__(self) -> None:
        if self.client is None:
            self.client = openai.OpenAI(
                base_url=self.endpoint.base_url,
                api_key=self.endpoint.api_key,
                max_retries=0,
                timeout=self.timeout_s,
            )
        self.request_params = {
            "model": self.endpoint.model,
            "temperature": self.temperature,
            "seed": self.seed,
            "enable_thinking": self.enable_thinking,
        }

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str | None = None,
    ) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "model": self.endpoint.model,
            "messages": messages,
            "temperature": self.temperature,
            "seed": self.seed,
            "extra_body": {"enable_thinking": self.enable_thinking},
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["parallel_tool_calls"] = False
        if tool_choice:
            kwargs["tool_choice"] = tool_choice

        retries = 0
        started = time.monotonic()
        while True:
            try:
                raw = self.client.chat.completions.create(**kwargs)
                break
            except _RETRYABLE as exc:
                if retries >= self.max_retries:
                    raise LLMError(str(exc), type(exc).__name__, retries) from exc
                self.sleep(_BACKOFF_BASE_S * 2**retries)
                retries += 1
            except openai.APIStatusError as exc:
                raise LLMError(str(exc), type(exc).__name__, retries) from exc
        return _parse(raw, retries, int((time.monotonic() - started) * 1000))


def _parse(raw: Any, retries: int, latency_ms: int) -> LLMResponse:
    choice = raw.choices[0]
    msg = choice.message
    calls = [
        ToolCall(id=c.id, name=c.function.name, arguments=c.function.arguments or "")
        for c in (msg.tool_calls or [])
    ]
    usage = raw.usage
    cached = None
    details = getattr(usage, "prompt_tokens_details", None) if usage else None
    if details is not None:
        cached = getattr(details, "cached_tokens", None)
    return LLMResponse(
        content=msg.content,
        tool_calls=calls,
        finish_reason=choice.finish_reason,
        usage=Usage(
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage, "completion_tokens", 0) or 0,
            cached_tokens=cached,
        ),
        model=getattr(raw, "model", None),
        response_id=getattr(raw, "id", None),
        reasoning=getattr(msg, "reasoning_content", None),
        retries=retries,
        latency_ms=latency_ms,
    )
