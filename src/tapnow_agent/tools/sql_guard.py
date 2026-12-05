"""Read-only SQL execution with defense in depth (ARCHITECTURE §2.5).

Layers: read-only connection, engine-level authorizer, text pre-check, bounded execution.
The authorizer is the security boundary; the text pre-check only gives early, clear errors.
"""

from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tapnow_agent.config import RESULT_MAX_ROWS, SQL_TIMEOUT_S

READ_ONLY_HINT = "当前环境只读；可以用 SELECT 列出需要处理的记录，交给有权限的人执行。"

# Numeric values of sqlite3 authorizer action codes (stable across SQLite versions).
_ALLOWED_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
    33,  # SQLITE_RECURSIVE (recursive CTE); not exported by Python 3.10's sqlite3
}

_WRITE_KEYWORDS = {
    "insert",
    "update",
    "delete",
    "drop",
    "create",
    "alter",
    "replace",
    "pragma",
    "attach",
    "detach",
    "vacuum",
    "reindex",
    "truncate",
    "analyze",
}


class ToolError(Exception):
    """A structured, model-visible tool failure (ARCHITECTURE §2.4 error envelope)."""

    def __init__(self, type_: str, message: str, *, retryable: bool, hint: str = "") -> None:
        super().__init__(message)
        self.type = type_
        self.message = message
        self.retryable = retryable
        self.hint = hint

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.type,
            "message": self.message,
            "retryable": self.retryable,
            "hint": self.hint,
        }


@dataclass(frozen=True)
class SqlResult:
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool
    executed_sql: str


def _authorizer(action: int, *_args: Any) -> int:
    return sqlite3.SQLITE_OK if action in _ALLOWED_ACTIONS else sqlite3.SQLITE_DENY


def open_readonly(db_path: Path, *, guarded: bool = True) -> sqlite3.Connection:
    """Open the database read-only; `guarded=True` also installs the engine-level authorizer."""
    if not db_path.exists():
        raise FileNotFoundError(f"database not found: {db_path} (run data/generate_db.py)")
    conn = sqlite3.connect(
        f"{db_path.resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False
    )
    if guarded:
        conn.set_authorizer(_authorizer)
    return conn


def _strip_leading_comments(sql: str) -> str:
    text = sql.strip()
    while True:
        if text.startswith("--"):
            nl = text.find("\n")
            text = "" if nl == -1 else text[nl + 1 :].lstrip()
        elif text.startswith("/*"):
            end = text.find("*/")
            text = "" if end == -1 else text[end + 2 :].lstrip()
        else:
            return text


def detect_write_keyword(sql: str) -> str | None:
    """Return the uppercase write/admin keyword if the statement starts with one."""
    text = _strip_leading_comments(sql).rstrip().rstrip(";").rstrip()
    if not text:
        return None
    first = re.match(r"[A-Za-z]+", text)
    keyword = first.group(0).lower() if first else ""
    return keyword.upper() if keyword in _WRITE_KEYWORDS else None


def precheck(sql: str) -> str:
    """Early, clear errors for obvious misuse. Returns the statement without trailing semicolons."""
    text = _strip_leading_comments(sql).rstrip().rstrip(";").rstrip()
    if not text:
        raise ToolError("invalid_args", "SQL 为空", retryable=True, hint="提供一条 SELECT 语句")
    blocked = detect_write_keyword(sql)
    if blocked is not None:
        raise ToolError(
            "permission_denied",
            f"不允许 {blocked} 操作",
            retryable=False,
            hint=READ_ONLY_HINT,
        )
    first = re.match(r"[A-Za-z]+", text)
    keyword = first.group(0).lower() if first else ""
    if keyword not in {"select", "with"}:
        raise ToolError(
            "sql_syntax",
            "只支持以 SELECT 或 WITH 开头的单条查询",
            retryable=True,
            hint="改写为单条 SELECT / WITH 查询",
        )
    return text


def _map_error(exc: sqlite3.Error) -> ToolError:
    msg = str(exc)
    low = msg.lower()
    if "not authorized" in low or "readonly" in low or "read-only" in low:
        return ToolError("permission_denied", "操作未被授权", retryable=False, hint=READ_ONLY_HINT)
    if "interrupted" in low:
        return ToolError(
            "timeout",
            f"查询超过 {SQL_TIMEOUT_S:g} 秒被中止",
            retryable=True,
            hint="缩小日期范围、加过滤条件或先聚合再查询",
        )
    if "no such column" in low or "no such table" in low:
        return ToolError(
            "unknown_column",
            msg,
            retryable=True,
            hint="先调用 get_schema 核对表名与列名",
        )
    if "only execute one statement" in low:
        return ToolError("sql_syntax", "一次只能执行一条语句", retryable=True, hint="去掉多余语句")
    return ToolError("sql_syntax", msg, retryable=True, hint="检查 SQL 语法")


def run_select(
    conn: sqlite3.Connection,
    sql: str,
    *,
    max_rows: int = RESULT_MAX_ROWS,
    timeout_s: float = SQL_TIMEOUT_S,
) -> SqlResult:
    """Execute one guarded SELECT, returning at most `max_rows` rows and a truncation flag."""
    text = precheck(sql)
    wrapped = f"SELECT * FROM (\n{text}\n) LIMIT {max_rows + 1}"
    deadline = time.monotonic() + timeout_s
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
    try:
        cur = conn.execute(wrapped)
        fetched = cur.fetchall()
        columns = [d[0] for d in cur.description]
    except (sqlite3.Error, sqlite3.Warning) as exc:
        raise _map_error(exc) from exc
    finally:
        conn.set_progress_handler(None, 0)
    truncated = len(fetched) > max_rows
    rows = [list(r) for r in fetched[:max_rows]]
    return SqlResult(columns=columns, rows=rows, truncated=truncated, executed_sql=text)
