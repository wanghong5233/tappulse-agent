"""Hand-rolled agent loop: guards, tool dispatch, forced finalization (ARCHITECTURE §2.1-2.2)."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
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
from tapnow_agent.permissions import PermissionDecision, PermissionGate
from tapnow_agent.state import (
    ArtifactStore,
    CachedCall,
    InMemoryArtifactStore,
    SessionState,
    Step,
    TurnState,
)
from tapnow_agent.tools.registry import TOOL_SCHEMA_VERSION, Registry, ToolResult
from tapnow_agent.trace import Span, TraceRecorder, build_run_config

logger = logging.getLogger(__name__)

AGENT_NAME = "tapnow_agent"
LLM_FAILED_TEXT = "模型服务暂时不可用，本轮未能完成，请稍后重试。"
EMPTY_FINAL_TEXT = "预算已用尽，未能基于已有证据生成回答。"
MAX_CITATION_RETRIES = 2
_STEP_CITE_RE = re.compile(r"\[S(\d+)\]")
_PCT_RE = re.compile(r"(?<![A-Za-z0-9.])\d+(?:\.\d+)?%")
UNBACKED_RETRY_TEXT = (
    "[系统提示] 校验未通过：候选回答引用了尚未成功执行的步骤编号，或在零工具调用下给出了统计数字。"
    "禁止凭空编造数字或 [S#] 引用：请先通过 tool_calls 调用只读工具查询真实数据后再作答；"
    "若确属只读拒绝、超出能力范围或需追问澄清，请直接说明，不得包含虚构数字或 [S#]。"
)
REPEAT_WARNING = (
    "与 {step} 的工具和参数完全相同，返回缓存结果，未重新执行；请换一个查询或直接作答。"
)

STOP_REASON_TEXT = {
    "max_steps": "本轮工具调用次数已达上限",
    "token_budget": "本轮 token 预算已用尽",
    "repeat_loop_abort": "检测到重复调用同一工具和参数",
    "error_abort": "工具连续出错",
    "permission_abort": "检测到重复越权请求，执行层已强制阻断",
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
        permission_gate: PermissionGate | None = None,
        artifact_store: ArtifactStore | None = None,
        on_step: Callable[[Step, int], None] | None = None,
        on_guardrail: Callable[[str, str], None] | None = None,
        on_compaction: Callable[[int, int, int], None] | None = None,
    ) -> None:
        self.llm = llm
        self.registry = registry
        self.system_prompt = system_prompt
        self.limits = limits or Limits()
        self.guards = Guards(self.limits)
        self.permissions = permission_gate or PermissionGate()
        self.on_step = on_step
        self.on_guardrail = on_guardrail
        self.on_compaction = on_compaction
        self.state = SessionState(
            evidence=artifact_store if artifact_store is not None else InMemoryArtifactStore()
        )
        self.trace_path = trace_path
        self._tool_schemas = registry.schemas
        run_config = build_run_config(
            llm.request_params,
            prompt_version=prompt_version,
            system_prompt=system_prompt,
            tool_schema_version=TOOL_SCHEMA_VERSION,
            tool_schema_sha256=registry.schema_sha256,
            limits=self.limits.as_dict(),
            db_path=registry.db_path,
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

    def snapshot_record(self) -> dict[str, Any]:
        """Non-destructive snapshot of the session trace for mid-session `/report` export."""
        if self.record is not None:
            return self.record
        status = "crashed" if self._crash else "completed"
        return self.trace.session_record(status, self._crash)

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
            with self.trace.invoke_turn(
                turn.turn_index,
                agent_name=AGENT_NAME,
                session_id=self.state.session_id,
                user_input=user_text,
            ) as root:
                final, reason = self._drive(turn, root)
                turn.stop_reason = reason
                self.trace.finish_turn(root, final, reason)
        except BaseException as exc:
            self._crash = {"type": type(exc).__name__, "message": str(exc)}
            raise
        return TurnResult(turn.turn_index, final, reason)

    def _unbacked_output_reason(self, user_text: str, text: str) -> str | None:
        cited = {f"S{m}" for m in _STEP_CITE_RE.findall(text)}
        ok_steps = {s.step_id for s in self.state.evidence.values() if s.ok}
        phantom = sorted(cited - ok_steps)
        if phantom:
            return f"phantom_citation:{','.join(phantom)}"
        if len(self.state.evidence) == 0:
            pcts = sorted(set(_PCT_RE.findall(text)) - set(_PCT_RE.findall(user_text)))
            if pcts:
                return f"zero_tool_numeric:{','.join(pcts[:3])}"
        return None

    def _emit_guardrail(
        self,
        turn_index: int,
        root: Span,
        *,
        name: str,
        decision: str,
        reason: str,
        state_path: tuple[str, ...] | None = None,
    ) -> None:
        self.trace.record_guardrail(
            turn_index,
            root,
            name=name,
            decision=decision,
            reason=reason,
            state_path=state_path,
        )
        if self.on_guardrail is not None:
            detail = f"{reason} ({'→'.join(state_path)})" if state_path else reason
            self.on_guardrail(name, detail)

    def _drive(self, turn: TurnState, root: Span) -> tuple[str, str]:
        citation_retries = 0
        user_text = str(root.attributes.get("tapnow.user_input") or "")
        while True:
            try:
                resp = self._chat(turn, root, forced=False)
            except LLMError:
                return self._llm_failed(turn)
            if not resp.tool_calls:
                text = resp.content or ""
                unbacked = self._unbacked_output_reason(user_text, text)
                if unbacked is not None and citation_retries < MAX_CITATION_RETRIES:
                    citation_retries += 1
                    self.state.total_input_tokens += resp.usage.input_tokens
                    self.state.total_output_tokens += resp.usage.output_tokens
                    self._emit_guardrail(
                        turn.turn_index,
                        root,
                        name="unbacked_citation",
                        decision="warn",
                        reason=unbacked,
                    )
                    self.state.add_message(
                        turn.turn_index,
                        {
                            "role": "assistant",
                            "content": "[候选草稿含未执行的步骤引用或无依据数字，已被系统守卫拦截]",
                        },
                    )
                    self.state.add_message(
                        turn.turn_index, {"role": "user", "content": UNBACKED_RETRY_TEXT}
                    )
                    continue
                self.state.append_assistant(turn.turn_index, resp)
                return text, "final_answer"
            self.state.append_assistant(turn.turn_index, resp)
            for i, call in enumerate(resp.tool_calls):
                verdict = self.guards.before_call(call, turn)
                if verdict.abort_reason:
                    self._emit_guardrail(
                        turn.turn_index,
                        root,
                        name=verdict.guard or "guard",
                        decision="abort",
                        reason=verdict.abort_reason,
                    )
                    self.state.skip_calls(turn.turn_index, resp.tool_calls[i:])
                    return self._force_finalize(turn, root, verdict.abort_reason)
                perm = self._check_permission(turn, call, verdict)
                if perm is not None and perm.aborted:
                    self._emit_guardrail(
                        turn.turn_index,
                        root,
                        name=perm.guardrail or "permission_policy",
                        decision="abort",
                        reason="permission_abort",
                        state_path=tuple(s.value for s in perm.transitions),
                    )
                    self.state.skip_calls(turn.turn_index, resp.tool_calls[i:])
                    return self._force_finalize(turn, root, "permission_abort")
                abort_after = self._execute(turn, root, call, verdict, perm)
                if abort_after is not None:
                    self.state.skip_calls(turn.turn_index, resp.tool_calls[i + 1 :])
                    return self._force_finalize(turn, root, abort_after)
            wrap_up = self.guards.after_round(turn)
            if wrap_up:
                reason, guard = wrap_up
                self._emit_guardrail(
                    turn.turn_index, root, name=guard, decision="abort", reason=reason
                )
                return self._force_finalize(turn, root, reason)

    def _check_permission(
        self, turn: TurnState, call: ToolCall, verdict: Verdict
    ) -> PermissionDecision | None:
        if verdict.cached is not None:
            return None
        tool = self.registry.get(call.name)
        return self.permissions.evaluate(
            tool_name=call.name,
            level=tool.permission if tool is not None else None,
            arguments=call.arguments,
            arg_inspector=tool.arg_inspector if tool is not None else None,
            prior_denials=turn.permission_denials,
        )

    def _chat(self, turn: TurnState, root: Span, *, forced: bool) -> LLMResponse:
        built = context.build(self.state, self.system_prompt, turn.turn_index)
        if built.newly_cleared:
            self.trace.record_compaction(
                turn.turn_index,
                root,
                tokens_before=built.tokens_before,
                tokens_after=built.tokens_after,
                cleared_steps=built.newly_cleared,
                pruned_steps=built.pruned_steps,
                pinned_steps=built.pinned_steps,
            )
            if self.on_compaction is not None:
                self.on_compaction(
                    built.tokens_before, built.tokens_after, len(built.newly_cleared)
                )
        with self.trace.chat_call(
            turn.turn_index,
            root,
            request_params=self.llm.request_params,
            messages=built.messages,
            forced=forced,
        ) as sp:
            try:
                resp = self.llm.chat(built.messages, self._tool_schemas, "none" if forced else None)
            except LLMError as exc:
                self.trace.fail_chat(sp, exc)
                raise
            self.trace.finish_chat(sp, resp)
        turn.add_usage(resp.usage)
        return resp

    def _execute(
        self,
        turn: TurnState,
        root: Span,
        call: ToolCall,
        verdict: Verdict,
        perm: PermissionDecision | None,
    ) -> str | None:
        tool = self.registry.get(call.name)
        pin_candidate = bool(tool and tool.pin_in_context)
        post_guard: tuple[str, str, str, tuple[str, ...] | None] | None = None
        abort_after: str | None = None

        with self.trace.tool_call(
            turn.turn_index, root, name=call.name, call_id=call.id, arguments=call.arguments
        ) as sp:
            cached = verdict.cached
            result: ToolResult
            warning: str | None = None
            if cached is not None:
                result = cached.result
                warning = REPEAT_WARNING.format(step=cached.step_id)
                self._emit_guardrail(
                    turn.turn_index, root, name="repeat_call", decision="warn", reason=warning
                )
            elif perm is not None and not perm.allowed:
                result = self.registry.denied_result(call.name, perm.to_error())
                turn.note_permission_denial()
                post_guard = (
                    perm.guardrail or "permission_policy",
                    "block",
                    perm.reason,
                    tuple(s.value for s in perm.transitions),
                )
            else:
                result = self.registry.execute(call.name, call.arguments)
                turn.note_result(call.name, result)
                if result.error and result.error["type"] == "permission_denied":
                    if turn.permission_denials >= 2:
                        post_guard = ("sql_readonly", "abort", "permission_abort", None)
                        abort_after = "permission_abort"
                    else:
                        post_guard = ("sql_readonly", "block", result.error["message"], None)

            step = self.state.record_step(
                turn,
                call,
                result,
                warning=warning,
                cache_hit=cached is not None,
                pin_candidate=pin_candidate,
            )
            is_perm_denied = bool(result.error and result.error["type"] == "permission_denied")
            if cached is None and (result.ok or not is_perm_denied):
                turn.seen_fingerprints[verdict.fingerprint] = CachedCall(1, result, step.step_id)
            self.trace.finish_tool(sp, step, result)

        if self.on_step is not None:
            self.on_step(step, sp.duration_ms or 0)

        if post_guard is not None:
            g_name, g_decision, g_reason, g_path = post_guard
            self._emit_guardrail(
                turn.turn_index,
                root,
                name=g_name,
                decision=g_decision,
                reason=g_reason,
                state_path=g_path,
            )
        return abort_after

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
