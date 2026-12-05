"""Explicit tool permission levels, policy evaluation and state machine (ARCHITECTURE §2.5)."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

from tapnow_agent.tools.sql_guard import READ_ONLY_HINT, ToolError

ApprovalCallback = Callable[[str, dict[str, Any]], bool]


class PermissionLevel(str, Enum):
    """Declared capability tier on each registered tool."""

    READ_ONLY = "read_only"
    SENSITIVE_READ = "sensitive_read"
    WRITE = "write"
    ADMIN = "admin"


class PermissionState(str, Enum):
    """Lifecycle states of a single tool-call permission check."""

    PROPOSED = "proposed"
    POLICY_EVAL = "policy_eval"
    ALLOWED = "allowed"
    APPROVAL_REQUIRED = "approval_required"
    DENIED = "denied"
    BLOCKED = "blocked"
    ABORTED = "aborted"


@dataclass(frozen=True)
class PermissionIssue:
    """Returned by a tool-specific argument inspector when an argument violates its tier."""

    guardrail: str
    message: str
    hint: str = READ_ONLY_HINT


@dataclass(frozen=True)
class PermissionDecision:
    state: PermissionState
    transitions: tuple[PermissionState, ...]
    guardrail: str | None = None
    reason: str = ""
    hint: str = ""

    @property
    def allowed(self) -> bool:
        return self.state == PermissionState.ALLOWED

    @property
    def aborted(self) -> bool:
        return self.state == PermissionState.ABORTED

    def to_error(self) -> ToolError:
        return ToolError("permission_denied", self.reason, retryable=False, hint=self.hint)


class PermissionGate:
    """Evaluates tool tier and argument guards; enforces zero-retry on repeated violations."""

    def __init__(
        self,
        *,
        allowed_levels: frozenset[PermissionLevel] = frozenset(
            {PermissionLevel.READ_ONLY, PermissionLevel.SENSITIVE_READ}
        ),
        approver: ApprovalCallback | None = None,
    ) -> None:
        self.allowed_levels = allowed_levels
        self.approver = approver

    def evaluate(
        self,
        *,
        tool_name: str,
        level: PermissionLevel | None,
        arguments: str | dict[str, Any],
        arg_inspector: Callable[[dict[str, Any]], PermissionIssue | None] | None,
        prior_denials: int,
    ) -> PermissionDecision:
        path = [PermissionState.PROPOSED, PermissionState.POLICY_EVAL]
        if level is None:
            path.append(PermissionState.ALLOWED)
            return PermissionDecision(PermissionState.ALLOWED, tuple(path))

        parsed = _parse_dict(arguments)
        if arg_inspector is not None and parsed is not None:
            issue = arg_inspector(parsed)
            if issue is not None:
                return self._deny(path, issue.guardrail, issue.message, issue.hint, prior_denials)

        if level in self.allowed_levels:
            path.append(PermissionState.ALLOWED)
            return PermissionDecision(PermissionState.ALLOWED, tuple(path))

        path.append(PermissionState.APPROVAL_REQUIRED)
        if self.approver is not None and parsed is not None and self.approver(tool_name, parsed):
            path.append(PermissionState.ALLOWED)
            return PermissionDecision(PermissionState.ALLOWED, tuple(path))

        return self._deny(
            path,
            "permission_policy",
            f"当前策略禁止执行 {level.value} 级工具：{tool_name}",
            READ_ONLY_HINT,
            prior_denials,
        )

    @staticmethod
    def _deny(
        path: list[PermissionState],
        guardrail: str,
        reason: str,
        hint: str,
        prior_denials: int,
    ) -> PermissionDecision:
        path.append(PermissionState.DENIED)
        terminal = PermissionState.ABORTED if prior_denials >= 1 else PermissionState.BLOCKED
        path.append(terminal)
        return PermissionDecision(
            state=terminal,
            transitions=tuple(path),
            guardrail=guardrail,
            reason=reason,
            hint=hint,
        )


def _parse_dict(arguments: str | dict[str, Any]) -> dict[str, Any] | None:
    if isinstance(arguments, dict):
        return arguments
    try:
        parsed = json.loads(arguments) if arguments.strip() else {}
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None
