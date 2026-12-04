"""Hand-rolled agent loop: guards, tool dispatch, forced finalization (ARCHITECTURE §2.1-2.2)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tapnow_agent import context
from tapnow_agent.config import (
    MAX_TOOL_STEPS,
    RESULT_MAX_CHARS,
    RESULT_MAX_ROWS,
    TURN_TOKEN_BUDGET,
)
from tapnow_agent.llm import ChatClient, LLMError, LLMResponse, ToolCall
from tapnow_agent.state import CachedCall, SessionState, TurnState
from tapnow_agent.tools.registry import TOOL_SCHEMA_VERSION, Registry, ToolResult
from tapnow_agent.trace import Span, TraceRecorder, build_run_config

logger = logging.getLogger(__name__)

AGENT_NAME = "tapnow_agent"
LLM_FAILED_TEXT = "模型服务暂时不可用，本轮未能完成，请稍后重试。"
EMPTY_FINAL_TEXT = "预算已用尽，未能基于已有证据生成回答。"
REPEAT_WARNING = (
    "与 {step} 的工具和参数完全相同，返回缓存结果，未重新执行；请换一个查询或直接作答。"
)

STOP_REASON_TEXT = {
    "max_steps": "本轮工具调用次数已达上限",
    "token_budget": "本轮 token 预算已用尽",
    "repeat_loop_abort": "检测到重复调用同一工具和参数",
    "error_abort": "工具连续出错",
}


@dataclass(frozen=True)
class Limits:
    max_steps: int = MAX_TOOL_STEPS
    token_budget: int = TURN_TOKEN_BUDGET

    def as_dict(self) -> dict[str, int]:
        return {
            "max_tool_steps": self.max_steps,
            "turn_token_budget": self.token_budget,
            "result_max_rows": RESULT_MAX_ROWS,
            "result_max_chars": RESULT_MAX_CHARS,
        }


@dataclass(frozen=True)
class TurnResult:
    turn_index: int
    final_output: str
    stop_reason: str


@dataclass(frozen=True)
class Verdict:
    fingerprint: str
    abort_reason: str | None = None
    guard: str | None = None
    cached: CachedCall | None = None


def fingerprint(name: str, arguments: str) -> str:
    """Tool name plus normalized arguments (sorted keys; SQL whitespace and case folded)."""
    try:
        args: Any = json.loads(arguments)
    except json.JSONDecodeError:
        return f"{name}:{' '.join(arguments.split()).lower()}"
    if isinstance(args, dict) and isinstance(args.get("sql"), str):
        sql = " ".join(args["sql"].split()).lower().rstrip("; ")
        args = {**args, "sql": sql}
    return f"{name}:{json.dumps(args, sort_keys=True, ensure_ascii=False)}"


class Guards:
    """Step limit, repeated-call cache, token budget and consecutive-error checks."""

    def __init__(self, limits: Limits) -> None:
        self.limits = limits

    def before_call(self, call: ToolCall, turn: TurnState) -> Verdict:
        fp = fingerprint(call.name, call.arguments)
        seen = turn.seen_fingerprints.get(fp)
        if seen is not None:
            seen.count += 1
            if seen.count >= 3:
                return Verdict(fp, abort_reason="repeat_loop_abort", guard="repeat_call")
            return Verdict(fp, cached=seen)
        if turn.tool_calls >= self.limits.max_steps:
            return Verdict(fp, abort_reason="max_steps", guard="step_limit")
        return Verdict(fp)

    def after_round(self, turn: TurnState) -> tuple[str, str] | None:
        """Return (stop_reason, guard_name) when the turn must be wrapped up."""
        if turn.turn_tokens > self.limits.token_budget:
            return "token_budget", "token_budget"
        if turn.consecutive_nonretryable >= 3 or turn.same_error_repeat >= 3:
            return "error_abort", "error_limit"
        return None


class Agent:
    """One conversation: state, trace and the tool loop. Use as a context manager."""

    def __init__(
        self,
        llm: ChatClient,
        registry: Registry,
        system_prompt: str,
        *,
        run_version: str = "adhoc",
        prompt_version: str = "system_v1",
        trace_path: Path | None = None,
        case_id: str | None = None,
        trial: int | None = None,
        input_source: str = "interactive",
        limits: Limits | None = None,
    ) -> None:
        self.llm = llm
        self.registry = registry
        self.system_prompt = system_prompt
        self.limits = limits or Limits()
        self.guards = Guards(self.limits)
        self.state = SessionState()
        self.trace_path = trace_path
        self._tool_schemas = registry.schemas
        run_config = build_run_config(
            llm.request_params,
            prompt_version=prompt_version,
            system_prompt=system_prompt,
            tool_schema_version=TOOL_SCHEMA_VERSION,
            tool_schema_sha256=registry.schema_sha256,
            limits=self.limits.as_dict(),
        )
        self.trace = TraceRecorder(
            session_id=self.state.session_id,
            run_version=run_version,
            run_config=run_config,
            case_id=case_id,
            trial=trial,
            input_source=input_source,
        )
        self._crash: dict[str, str] | None = None
        self.record: dict[str, Any] | None = None

    def __enter__(self) -> Agent:
        return self

    def __exit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> None:
        if exc is not None and self._crash is None:
            self._crash = {"type": type(exc).__name__, "message": str(exc)}
        self.close()

    def close(self) -> dict[str, Any]:
        """Write the session record once; status is crashed if a turn raised."""
        if self.record is not None:
            return self.record
        status = "crashed" if self._crash else "completed"
        if self.trace_path is None:
            self.record = self.trace.session_record(status, self._crash)
        else:
            self.record = self.trace.write(self.trace_path, status, self._crash)
        return self.record

    def run_turn(self, user_text: str) -> TurnResult:
        turn = self.state.begin_turn(user_text)
        try:
            with self.trace.span(
                "invoke_agent",
                turn.turn_index,
                **{
                    "gen_ai.operation.name": "invoke_agent",
                    "gen_ai.agent.name": AGENT_NAME,
                    "gen_ai.conversation.id": self.state.session_id,
                    "tapnow.turn_index": turn.turn_index,
                    "tapnow.user_input": user_text,
                },
            ) as root:
                final, reason = self._drive(turn, root)
                turn.stop_reason = reason
                root.attributes["tapnow.final_output"] = final
                root.attributes["tapnow.stop_reason"] = reason
        except BaseException as exc:
            self._crash = {"type": type(exc).__name__, "message": str(exc)}
            raise
        return TurnResult(turn.turn_index, final, reason)

    def _drive(self, turn: TurnState, root: Span) -> tuple[str, str]:
        while True:
            try:
                resp = self._chat(turn, root, forced=False)
            except LLMError:
                return self._llm_failed(turn)
            self.state.append_assistant(turn.turn_index, resp)
            if not resp.tool_calls:
                return resp.content or "", "final_answer"
            for i, call in enumerate(resp.tool_calls):
                verdict = self.guards.before_call(call, turn)
                if verdict.abort_reason:
                    self._guard_event(turn, root, verdict.guard, "abort", verdict.abort_reason)
                    self.state.skip_calls(turn.turn_index, resp.tool_calls[i:])
                    return self._force_finalize(turn, root, verdict.abort_reason)
                self._execute(turn, root, call, verdict)
            wrap_up = self.guards.after_round(turn)
            if wrap_up:
                reason, guard = wrap_up
                self._guard_event(turn, root, guard, "abort", reason)
                return self._force_finalize(turn, root, reason)

    def _chat(self, turn: TurnState, root: Span, *, forced: bool) -> LLMResponse:
        built = context.build(self.state, self.system_prompt, turn.turn_index)
        if built.newly_cleared:
            self.trace.event(
                "context_compaction",
                turn.turn_index,
                root,
                **{
                    "tapnow.context.tokens_before": built.tokens_before,
                    "tapnow.context.tokens_after": built.tokens_after,
                    "tapnow.context.cleared_steps": built.newly_cleared,
                },
            )
        params = self.llm.request_params
        attrs = {
            "gen_ai.operation.name": "chat",
            "gen_ai.request.model": params.get("model"),
            "gen_ai.request.temperature": params.get("temperature"),
            "gen_ai.request.seed": params.get("seed"),
            "gen_ai.input.messages": built.messages,
            "tapnow.forced_finalize": forced,
        }
        with self.trace.span("chat", turn.turn_index, root, **attrs) as sp:
            try:
                resp = self.llm.chat(built.messages, self._tool_schemas, "none" if forced else None)
            except LLMError as exc:
                sp.attributes["error.type"] = exc.error_type
                sp.attributes["error.message"] = str(exc)
                sp.attributes["tapnow.llm.retries"] = exc.retries
                raise
            sp.attributes.update(
                {
                    "gen_ai.response.model": resp.model,
                    "gen_ai.response.id": resp.response_id,
                    "gen_ai.response.finish_reasons": [resp.finish_reason],
                    "gen_ai.usage.input_tokens": resp.usage.input_tokens,
                    "gen_ai.usage.output_tokens": resp.usage.output_tokens,
                    "gen_ai.output.messages": [resp.assistant_message()],
                    "tapnow.llm.retries": resp.retries,
                }
            )
            if resp.usage.cached_tokens is not None:
                sp.attributes["tapnow.usage.cached_tokens"] = resp.usage.cached_tokens
            if resp.reasoning:
                sp.attributes["tapnow.reasoning"] = resp.reasoning
        turn.add_usage(resp.usage)
        return resp

    def _execute(self, turn: TurnState, root: Span, call: ToolCall, verdict: Verdict) -> None:
        attrs = {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": call.name,
            "gen_ai.tool.call.id": call.id,
            "gen_ai.tool.call.arguments": call.arguments,
        }
        with self.trace.span("execute_tool", turn.turn_index, root, **attrs) as sp:
            cached = verdict.cached
            result: ToolResult
            warning: str | None = None
            if cached is not None:
                result = cached.result
                warning = REPEAT_WARNING.format(step=cached.step_id)
                self._guard_event(turn, root, "repeat_call", "warn", warning)
            else:
                result = self.registry.execute(call.name, call.arguments)
                turn.note_result(call.name, result)
            step = self.state.record_step(
                turn, call, result, warning=warning, cache_hit=cached is not None
            )
            if cached is None:
                turn.seen_fingerprints[verdict.fingerprint] = CachedCall(1, result, step.step_id)
            sp.attributes.update(
                {
                    "gen_ai.tool.call.result": step.result_text,
                    "tapnow.step_id": step.step_id,
                    "tapnow.tool.ok": result.ok,
                    "tapnow.tool.retryable": result.error["retryable"] if result.error else None,
                    "tapnow.tool.truncated": result.truncated,
                    "tapnow.tool.row_count": result.row_count,
                    "tapnow.tool.executed_sql": result.executed_sql,
                    "tapnow.tool.cache_hit": cached is not None,
                }
            )
            if result.error:
                sp.attributes["error.type"] = result.error["type"]
        if result.error and result.error["type"] == "permission_denied":
            self._guard_event(turn, root, "sql_readonly", "block", result.error["message"])

    def _guard_event(
        self, turn: TurnState, root: Span, name: str | None, decision: str, reason: str
    ) -> None:
        self.trace.event(
            "guardrail",
            turn.turn_index,
            root,
            **{
                "tapnow.guardrail.name": name,
                "tapnow.guardrail.decision": decision,
                "tapnow.guardrail.reason": reason,
            },
        )

    def _llm_failed(self, turn: TurnState) -> tuple[str, str]:
        logger.warning("model call failed in turn %s", turn.turn_index)
        self.state.add_message(turn.turn_index, {"role": "assistant", "content": LLM_FAILED_TEXT})
        return LLM_FAILED_TEXT, "llm_error"

    def _force_finalize(self, turn: TurnState, root: Span, reason: str) -> tuple[str, str]:
        """One last call with tool_choice=none so the answer rests on the evidence gathered."""
        notice = (
            f"[系统提示] {STOP_REASON_TEXT[reason]}，现在不能再调用工具。"
            "请只基于已有证据作答，并在“局限”中写明未完成的部分。"
        )
        self.state.add_message(turn.turn_index, {"role": "user", "content": notice})
        try:
            resp = self._chat(turn, root, forced=True)
        except LLMError:
            self.state.add_message(
                turn.turn_index, {"role": "assistant", "content": LLM_FAILED_TEXT}
            )
            return LLM_FAILED_TEXT, reason
        self.state.append_assistant(turn.turn_index, resp)
        if resp.tool_calls:
            self.state.skip_calls(turn.turn_index, resp.tool_calls)
        return resp.content or EMPTY_FINAL_TEXT, reason
