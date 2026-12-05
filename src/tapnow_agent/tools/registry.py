"""Tool registry: pydantic params -> JSON Schema, validated dispatch, unified envelope.

One tool = one pydantic parameter model + one function + one description. The same model both
exports the schema shown to the LLM and validates arguments before execution (ARCHITECTURE §2.4).
"""

from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from tapnow_agent.config import DEFAULT_DB_PATH, RESULT_MAX_CHARS, RESULT_MAX_ROWS
from tapnow_agent.permissions import PermissionIssue, PermissionLevel
from tapnow_agent.tools.sql_guard import ToolError, open_readonly

TOOL_SCHEMA_VERSION = "tools_v1"


@dataclass
class ToolContext:
    """Per-registry execution context: guarded connection plus an executed-SQL audit list."""

    conn: sqlite3.Connection
    schema_conn: sqlite3.Connection
    executed_sql: list[str] = field(default_factory=list)

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        """Run a fixed, internally generated SELECT on the guarded connection and record it."""
        self.executed_sql.append(f"{' '.join(sql.split())} -- params={list(params)}")
        cur = self.conn.cursor()
        cur.row_factory = sqlite3.Row
        try:
            return cur.execute(sql, params).fetchall()
        except sqlite3.Error as exc:
            if "no such table" in str(exc).lower():
                raise ToolError(
                    "invalid_args",
                    f"当前数据源不包含预置业务表（{exc}）",
                    retryable=True,
                    hint="请先调用 get_schema 查看实际表结构，并用 run_sql 执行只读查询",
                ) from exc
            raise ToolError(
                "internal", f"内部查询失败：{exc}", retryable=False, hint="请报告该问题"
            ) from exc


@dataclass
class ToolOutput:
    data: dict[str, Any]
    row_count: int
    truncated: bool = False


@dataclass(frozen=True)
class ToolResult:
    tool: str
    ok: bool
    data: dict[str, Any] | None
    row_count: int
    truncated: bool
    error: dict[str, Any] | None
    executed_sql: list[str]
    full_data: dict[str, Any] | None = None

    def envelope(self, step_id: str, warning: str | None = None) -> dict[str, Any]:
        env: dict[str, Any] = {
            "step_id": step_id,
            "ok": self.ok,
            "data": self.data,
            "row_count": self.row_count,
            "truncated": self.truncated,
            "error": self.error,
        }
        if warning:
            env["warning"] = warning
        return env

    def to_text(self, step_id: str, warning: str | None = None) -> str:
        """The exact text the model sees as the tool message."""
        env = self.envelope(step_id, warning)
        return json.dumps(env, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    params_model: type[BaseModel]
    fn: Callable[[ToolContext, Any], ToolOutput]
    permission: PermissionLevel = PermissionLevel.READ_ONLY
    pin_in_context: bool = False
    arg_inspector: Callable[[dict[str, Any]], PermissionIssue | None] | None = None


def _inline_refs(node: Any, defs: dict[str, Any]) -> Any:
    if isinstance(node, dict):
        if "$ref" in node:
            target = defs[node["$ref"].split("/")[-1]]
            return _inline_refs(target, defs)
        cleaned: dict[str, Any] = {}
        for key, value in node.items():
            if key in {"title", "$defs"}:
                continue
            cleaned[key] = _inline_refs(value, defs)
        any_of = cleaned.get("anyOf")
        if isinstance(any_of, list):
            non_null = [x for x in any_of if x.get("type") != "null"]
            if len(non_null) == 1 and len(any_of) == 2:
                cleaned.pop("anyOf")
                cleaned = {**non_null[0], **cleaned}
        cleaned.pop("default", None)
        return cleaned
    if isinstance(node, list):
        return [_inline_refs(x, defs) for x in node]
    return node


def export_schema(model: type[BaseModel]) -> dict[str, Any]:
    """JSON Schema for the LLM: inlined (no `$ref`), no titles, nullable unions collapsed."""
    raw = model.model_json_schema()
    schema = _inline_refs(raw, raw.get("$defs", {}))
    schema.setdefault("properties", {})
    return schema


def _fit(data: dict[str, Any], max_rows: int, max_chars: int) -> tuple[dict[str, Any], bool]:
    """Cap list fields at `max_rows` and the compact JSON at `max_chars`; report truncation."""
    truncated = False

    def lists(d: dict[str, Any]) -> list[tuple[dict[str, Any], str]]:
        found: list[tuple[dict[str, Any], str]] = []
        for key, value in d.items():
            if isinstance(value, list):
                found.append((d, key))
            elif isinstance(value, dict):
                found.extend(lists(value))
        return found

    for holder, key in lists(data):
        if len(holder[key]) > max_rows:
            holder[key] = holder[key][:max_rows]
            truncated = True

    def size() -> int:
        return len(json.dumps(data, ensure_ascii=False, separators=(",", ":")))

    while size() > max_chars:
        candidates = [(h, k) for h, k in lists(data) if len(h[k]) > 1]
        if not candidates:
            raise ToolError(
                "internal", "结果过大且无法截断", retryable=False, hint="缩小查询范围后重试"
            )
        holder, key = max(
            candidates, key=lambda hk: len(json.dumps(hk[0][hk[1]], ensure_ascii=False))
        )
        holder[key] = holder[key][: max(1, len(holder[key]) // 2)]
        truncated = True
    return data, truncated


def _format_validation_error(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        loc = ".".join(str(x) for x in err["loc"]) or "arguments"
        msg = err["msg"].removeprefix("Value error, ")
        parts.append(f"{loc}: {msg}")
    return "; ".join(parts)


class Registry:
    def __init__(self, tools: list[Tool], db_path: Path = DEFAULT_DB_PATH) -> None:
        self._tools = {t.name: t for t in tools}
        self.db_path = db_path
        self._ctx: ToolContext | None = None

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    @staticmethod
    def denied_result(name: str, err: ToolError) -> ToolResult:
        return ToolResult(
            tool=name,
            ok=False,
            data=None,
            row_count=0,
            truncated=False,
            error=err.to_dict(),
            executed_sql=[],
        )

    @property
    def schemas(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": export_schema(t.params_model),
                },
            }
            for t in self._tools.values()
        ]

    @property
    def schema_sha256(self) -> str:
        canonical = json.dumps(self.schemas, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _context(self) -> ToolContext:
        if self._ctx is None:
            self._ctx = ToolContext(
                conn=open_readonly(self.db_path),
                schema_conn=open_readonly(self.db_path, guarded=False),
            )
        return self._ctx

    def close(self) -> None:
        if self._ctx is not None:
            self._ctx.conn.close()
            self._ctx.schema_conn.close()
            self._ctx = None

    def execute(self, name: str, arguments: str | dict[str, Any]) -> ToolResult:
        """Validate and run one tool call. Never raises: failures become error envelopes."""
        ctx = self._context()
        ctx.executed_sql = []
        try:
            return self._run(ctx, name, arguments)
        except ToolError as err:
            return self._failure(name, err, ctx)

    def _failure(self, name: str, err: ToolError, ctx: ToolContext) -> ToolResult:
        return ToolResult(
            tool=name,
            ok=False,
            data=None,
            row_count=0,
            truncated=False,
            error=err.to_dict(),
            executed_sql=list(ctx.executed_sql),
        )

    def _run(self, ctx: ToolContext, name: str, arguments: str | dict[str, Any]) -> ToolResult:
        tool = self._tools.get(name)
        if tool is None:
            raise ToolError(
                "invalid_args",
                f"未知工具：{name}",
                retryable=True,
                hint=f"可用工具：{', '.join(self._tools)}",
            )
        if isinstance(arguments, str):
            try:
                parsed = json.loads(arguments) if arguments.strip() else {}
            except json.JSONDecodeError as exc:
                raise ToolError(
                    "invalid_args",
                    f"参数不是合法 JSON：{exc.msg}",
                    retryable=True,
                    hint="按工具 Schema 提供 JSON 对象",
                ) from exc
        else:
            parsed = arguments
        if not isinstance(parsed, dict):
            raise ToolError("invalid_args", "参数必须是 JSON 对象", retryable=True, hint="")
        try:
            params = tool.params_model.model_validate(parsed)
        except ValidationError as exc:
            raise ToolError(
                "invalid_args",
                _format_validation_error(exc),
                retryable=True,
                hint="按工具 Schema 修正参数",
            ) from exc
        try:
            out = tool.fn(ctx, params)
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                raise ToolError(
                    "invalid_args",
                    f"当前数据源不包含预置业务表（{exc}）",
                    retryable=True,
                    hint="请先调用 get_schema 查看实际表结构，并用 run_sql 执行只读查询",
                ) from exc
            raise ToolError(
                "internal", f"数据库查询失败：{exc}", retryable=False, hint="请检查 SQL 与表结构"
            ) from exc
        full_snapshot = copy.deepcopy(out.data)
        data, cut = _fit(out.data, RESULT_MAX_ROWS, RESULT_MAX_CHARS)
        return ToolResult(
            tool=name,
            ok=True,
            data=data,
            row_count=out.row_count,
            truncated=out.truncated or cut,
            error=None,
            executed_sql=list(ctx.executed_sql),
            full_data=full_snapshot,
        )
