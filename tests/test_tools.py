"""Tool-level contracts: envelope shape, numbers vs direct SQL, decomposition identity."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from tapnow_agent.config import RESULT_MAX_CHARS
from tapnow_agent.tools.catalog import build_registry
from tapnow_agent.tools.registry import Registry

DEDUP = "rowid IN (SELECT MIN(rowid) FROM generation_tasks GROUP BY task_id)"


@pytest.fixture(scope="module")
def registry(db_path: Path) -> Iterator[Registry]:
    reg = build_registry(db_path)
    yield reg
    reg.close()


@pytest.fixture(scope="module")
def raw(db_path: Path) -> Iterator[sqlite3.Connection]:
    c = sqlite3.connect(db_path)
    yield c
    c.close()


def test_registry_exposes_six_flat_schemas(registry: Registry) -> None:
    assert registry.names == [
        "get_schema", "lookup_metric", "run_sql",
        "metric_timeseries", "compare_segments", "profile_data_quality",
    ]  # fmt: skip
    for spec in registry.schemas:
        assert spec["type"] == "function"
        blob = json.dumps(spec, ensure_ascii=False)
        assert "$ref" not in blob and "$defs" not in blob
        assert spec["function"]["description"]
        assert spec["function"]["parameters"]["type"] == "object"
    by_name = {s["function"]["name"]: s["function"]["parameters"] for s in registry.schemas}
    cmp_f = json.dumps(by_name["compare_segments"]["properties"]["filters"], ensure_ascii=False)
    ts_f = json.dumps(by_name["metric_timeseries"]["properties"]["filters"], ensure_ascii=False)
    assert "(null)" in cmp_f and "(null)" in ts_f
    assert len(registry.schema_sha256) == 64


def test_get_schema_is_compact_and_lists_only_partial_partitions(registry: Registry) -> None:
    res = registry.execute("get_schema", {})
    assert res.ok and res.truncated is False
    assert len(res.to_text("s1")) <= RESULT_MAX_CHARS
    partial = res.data["non_complete_partitions"]
    assert partial and all(p["load_status"] != "complete" for p in partial)
    assert "generation_tasks" in res.data["tables"]
    assert res.data["as_of_date"] == "2026-12-01"
    leaked = json.dumps(res.data, ensure_ascii=False)
    assert "bait" not in leaked and "E1:" not in leaked


def test_lookup_metric_hits_colloquial_term_and_misses_gracefully(registry: Registry) -> None:
    hit = registry.execute("lookup_metric", {"term": "失败率"})
    assert hit.ok and hit.row_count >= 1
    miss = registry.execute("lookup_metric", {"term": "zzzz-not-a-metric"})
    assert miss.ok and miss.row_count == 0
    assert miss.data["available_metric_keys"]


def test_run_sql_matches_direct_sql_and_records_executed_sql(
    registry: Registry, raw: sqlite3.Connection
) -> None:
    res = registry.execute("run_sql", {"sql": "SELECT COUNT(*) AS n FROM generation_tasks"})
    assert res.ok
    expected = raw.execute("SELECT COUNT(*) FROM generation_tasks").fetchone()[0]
    assert res.data["rows"] == [[expected]]
    assert res.executed_sql and "generation_tasks" in res.executed_sql[0]


def test_run_sql_empty_result_is_ok_not_error(registry: Registry) -> None:
    res = registry.execute("run_sql", {"sql": "SELECT * FROM users WHERE user_id = 'nobody'"})
    assert res.ok and res.row_count == 0 and res.error is None


def test_run_sql_truncates_to_30_rows(registry: Registry) -> None:
    res = registry.execute("run_sql", {"sql": "SELECT task_id FROM generation_tasks"})
    assert res.ok and res.row_count == 30 and res.truncated is True


def test_run_sql_error_envelope(registry: Registry) -> None:
    res = registry.execute("run_sql", {"sql": "DROP TABLE users"})
    assert not res.ok and res.data is None
    assert res.error["type"] == "permission_denied" and res.error["retryable"] is False
    env = res.envelope("s3")
    assert env["step_id"] == "s3" and env["ok"] is False


def test_invalid_args_and_unknown_tool_never_raise(registry: Registry) -> None:
    bad = registry.execute("metric_timeseries", {"metric": "nope", "start_date": "x"})
    assert not bad.ok and bad.error["type"] == "invalid_args"
    unknown = registry.execute("no_such_tool", {})
    assert not unknown.ok and "可用工具" in unknown.error["hint"]
    garbled = registry.execute("run_sql", "{not json")
    assert not garbled.ok and garbled.error["type"] == "invalid_args"


def test_timeseries_matches_direct_sql(registry: Registry, raw: sqlite3.Connection) -> None:
    res = registry.execute(
        "metric_timeseries",
        {"metric": "task_volume", "start_date": "2026-11-20", "end_date": "2026-11-22"},
    )
    assert res.ok and len(res.data["days"]) == 3
    for row in res.data["days"]:
        expected = raw.execute(
            f"SELECT COUNT(*) FROM generation_tasks WHERE created_date=? AND {DEDUP}",
            (row["date"],),
        ).fetchone()[0]
        assert row["value"] == expected


def test_timeseries_flags_known_outage_day(registry: Registry) -> None:
    res = registry.execute(
        "metric_timeseries",
        {"metric": "failure_rate", "start_date": "2026-11-10", "end_date": "2026-11-30"},
    )
    assert res.ok
    assert res.data["anomalous_dates"], "planted incidents should surface as |z|>=3 days"


def test_compare_segments_decomposition_sums_to_total_change(registry: Registry) -> None:
    res = registry.execute(
        "compare_segments",
        {
            "metric": "failure_rate",
            "target_start": "2026-11-17", "target_end": "2026-11-20",
            "baseline_start": "2026-11-10", "baseline_end": "2026-11-16",
            "dimension": "model",
        },
    )  # fmt: skip
    assert res.ok
    d = res.data
    assert d["decomposition"] == "kitagawa"
    t = d["total"]
    assert t["rate_effect"] + t["structure_effect"] == pytest.approx(t["change"], abs=2e-4)
    assert t["target_value"] - t["baseline_value"] == pytest.approx(t["change"], abs=2e-4)


def test_compare_segments_additive_metric_has_no_structure_term(registry: Registry) -> None:
    res = registry.execute(
        "compare_segments",
        {
            "metric": "task_volume",
            "target_start": "2026-11-17", "target_end": "2026-11-20",
            "baseline_start": "2026-11-10", "baseline_end": "2026-11-13",
            "dimension": "task_type",
        },
    )  # fmt: skip
    assert res.ok and res.data["decomposition"] == "additive"
    assert all(s["structure_effect"] is None for s in res.data["segments"])


def test_profile_data_quality_finds_planted_defects(
    registry: Registry, raw: sqlite3.Connection
) -> None:
    res = registry.execute(
        "profile_data_quality", {"start_date": "2026-11-01", "end_date": "2026-11-30"}
    )
    assert res.ok
    assert res.data["negative_tapies_rows"] >= 1
    assert res.data["duplicate_copies_by_day"]
    assert any(p["load_status"] != "complete" for p in res.data["non_complete_partitions"])
    dedup_failed = raw.execute(
        f"SELECT COUNT(*) FROM generation_tasks WHERE status='failed' AND {DEDUP} "
        "AND created_date BETWEEN '2026-11-01' AND '2026-11-30'"
    ).fetchone()[0]
    assert res.data["failed_distinct_tasks"] == dedup_failed
    assert res.data["failed_rows"] > res.data["failed_distinct_tasks"]


def test_external_sqlite_db_introspection_and_readonly_sql(tmp_path: Path) -> None:
    from tapnow_agent.tools.catalog import build_registry

    ext_db = tmp_path / "custom_biz.db"
    with sqlite3.connect(ext_db) as conn:
        conn.execute("CREATE TABLE orders (order_id TEXT, amount REAL, status TEXT)")
        conn.executemany(
            "INSERT INTO orders VALUES (?, ?, ?)",
            [("o1", 19.5, "paid"), ("o2", 42.0, "refunded")],
        )
    reg = build_registry(ext_db)
    try:
        schema = reg.execute("get_schema", {})
        assert schema.ok
        assert schema.data["source_mode"] == "external_custom"
        assert "orders" in schema.data["tables"]
        assert schema.data["row_counts"]["orders"] == 2

        lookup = reg.execute("lookup_metric", {"term": "gmv"})
        assert lookup.ok and lookup.row_count == 0

        ts = reg.execute(
            "metric_timeseries",
            {"metric": "failure_rate", "start_date": "2026-11-01", "end_date": "2026-11-05"},
        )
        assert not ts.ok and ts.error["type"] == "invalid_args" and ts.error["retryable"] is True

        sql_res = reg.execute(
            "run_sql", {"sql": "SELECT status, SUM(amount) FROM orders GROUP BY 1"}
        )
        assert sql_res.ok and sql_res.row_count == 2
    finally:
        reg.close()


def test_schema_pk_notes_and_run_sql_dedup_warning(registry: Registry) -> None:
    schema = registry.execute("get_schema", {})
    assert schema.ok
    pk_note = schema.data["primary_key_notes"]["generation_tasks"]
    assert "COUNT(DISTINCT task_id)" in pk_note and "created_date" in pk_note

    raw_cnt = registry.execute(
        "run_sql",
        {
            "sql": (
                "SELECT COUNT(*) AS cnt FROM generation_tasks "
                "WHERE created_date = '2026-11-19' AND model = 'flux-3'"
            )
        },
    )
    assert raw_cnt.ok and "warning" in raw_cnt.data
    assert "task_id" in raw_cnt.data["warning"]

    dedup_cnt = registry.execute(
        "run_sql",
        {
            "sql": (
                "SELECT COUNT(DISTINCT task_id) AS cnt FROM generation_tasks "
                "WHERE created_date = '2026-11-19' AND model = 'flux-3'"
            )
        },
    )
    assert dedup_cnt.ok and "warning" not in dedup_cnt.data
    assert dedup_cnt.data["rows"][0][0] < raw_cnt.data["rows"][0][0]


