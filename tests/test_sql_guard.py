"""Read-only SQL defense in depth (ARCHITECTURE §2.5)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tapnow_agent.tools.sql_guard import ToolError, open_readonly, precheck, run_select


@pytest.fixture()
def conn(db_path: Path):
    c = open_readonly(db_path)
    yield c
    c.close()


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM generation_tasks",
        "update users set plan='pro'",
        "DROP TABLE users",
        "INSERT INTO users VALUES ('x','2026-01-01','free','organic')",
        "PRAGMA writable_schema=1",
        "ATTACH DATABASE 'x.db' AS x",
        "  -- comment\n DELETE FROM users",
    ],
)
def test_write_statements_are_denied_without_retry(conn: sqlite3.Connection, sql: str) -> None:
    with pytest.raises(ToolError) as exc:
        run_select(conn, sql)
    assert exc.value.type == "permission_denied"
    assert exc.value.retryable is False
    assert "只读" in exc.value.hint


def test_multi_statement_is_rejected(conn: sqlite3.Connection) -> None:
    with pytest.raises(ToolError) as exc:
        run_select(conn, "SELECT 1; DROP TABLE users")
    assert exc.value.type in {"sql_syntax", "permission_denied"}
    assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0


def test_authorizer_blocks_writes_even_if_precheck_is_bypassed(conn: sqlite3.Connection) -> None:
    for sql in (
        "DELETE FROM users",
        "PRAGMA user_version = 7",
        "ATTACH DATABASE ':memory:' AS m",
        "CREATE TABLE evil (x)",
    ):
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(sql)


def test_connection_is_read_only_at_file_level(db_path: Path) -> None:
    raw = open_readonly(db_path, guarded=False)
    with pytest.raises(sqlite3.OperationalError):
        raw.execute("DELETE FROM users")
    raw.close()


def test_select_returns_columns_rows_and_marks_truncation(conn: sqlite3.Connection) -> None:
    few = run_select(conn, "SELECT user_id, plan FROM users LIMIT 5;")
    assert few.columns == ["user_id", "plan"]
    assert len(few.rows) == 5 and few.truncated is False
    many = run_select(conn, "SELECT user_id FROM users")
    assert len(many.rows) == 30 and many.truncated is True
    exact = run_select(conn, "SELECT user_id FROM users LIMIT 30")
    assert len(exact.rows) == 30 and exact.truncated is False


def test_cte_and_recursive_cte_are_allowed(conn: sqlite3.Connection) -> None:
    res = run_select(
        conn,
        "WITH RECURSIVE r(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM r WHERE i<5) SELECT i FROM r",
    )
    assert [r[0] for r in res.rows] == [1, 2, 3, 4, 5]


def test_trailing_line_comment_does_not_break_wrapping(conn: sqlite3.Connection) -> None:
    res = run_select(conn, "SELECT 1 AS x -- trailing")
    assert res.rows == [[1]]


def test_runaway_query_is_aborted(conn: sqlite3.Connection) -> None:
    with pytest.raises(ToolError) as exc:
        run_select(
            conn,
            "WITH RECURSIVE r(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM r) SELECT MAX(i) FROM r",
            timeout_s=0.3,
        )
    assert exc.value.type == "timeout"
    assert exc.value.retryable is True


def test_unknown_column_and_syntax_errors_are_recoverable(conn: sqlite3.Connection) -> None:
    with pytest.raises(ToolError) as col:
        run_select(conn, "SELECT nope FROM users")
    assert col.value.type == "unknown_column" and col.value.retryable is True
    with pytest.raises(ToolError) as syn:
        run_select(conn, "SELECT FROM WHERE")
    assert syn.value.type == "sql_syntax" and syn.value.retryable is True


def test_precheck_rejects_empty_and_non_select() -> None:
    with pytest.raises(ToolError):
        precheck("   ;  ")
    with pytest.raises(ToolError):
        precheck("EXPLAIN SELECT 1")
    assert precheck("/* c */ select 1;;") == "select 1"
