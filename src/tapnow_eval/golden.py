"""Golden facts: run each case's SQL on the generated database and cache by data fingerprint."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import numpy as np

from tapnow_agent.config import DEFAULT_DB_PATH, PROJECT_ROOT
from tapnow_agent.tools.semantic import METRIC_GLOSSARY
from tapnow_agent.tools.sql_guard import open_readonly
from tapnow_agent.trace import data_fingerprint
from tapnow_eval.cases import EvalCase, GoldenFact

DEFAULT_CACHE_PATH = PROJECT_ROOT / "data" / ".golden_cache" / "golden.json"

# Same de-duplication the metric glossary applies (one row per task_id, first row wins).
DEDUPED_TASKS = (
    "(SELECT * FROM generation_tasks WHERE rowid IN "
    "(SELECT MIN(rowid) FROM generation_tasks GROUP BY task_id))"
)
_METRIC_MACRO = re.compile(r"\{metric:([a-z0-9_]+)\}")
_METRICS = {m.metric_key: m for m in METRIC_GLOSSARY}


class GoldenError(RuntimeError):
    """A golden query returned nothing usable; the case would have no ground truth."""


def _metric_expr(match: re.Match[str]) -> str:
    metric = _METRICS.get(match.group(1))
    if metric is None or metric.numerator_sql is None:
        raise GoldenError(f"unknown or non-SQL metric in macro: {match.group(0)}")
    if metric.denominator_sql:
        return f"(({metric.numerator_sql}) * 1.0 / NULLIF(({metric.denominator_sql}), 0))"
    return f"({metric.numerator_sql})"


def expand(sql: str) -> str:
    """Expand {T} (de-duplicated tasks) and {metric:<key>} (glossary expression)."""
    return _METRIC_MACRO.sub(_metric_expr, sql.replace("{T}", DEDUPED_TASKS))


def compute_fact(conn: Any, fact: GoldenFact) -> Any:
    rows = conn.execute(expand(fact.sql)).fetchall()
    if not rows:
        raise GoldenError(f"{fact.id}: query returned no rows")
    if fact.kind == "quantile":
        values = [float(r[0]) for r in rows if r[0] is not None]
        if not values:
            raise GoldenError(f"{fact.id}: no values for quantile")
        assert fact.q is not None
        return float(np.percentile(values, fact.q * 100))
    first = rows[0]
    if any(v is None for v in first):
        raise GoldenError(f"{fact.id}: query returned NULL")
    if fact.kind == "empty":
        count = int(first[0])
        if count != 0:
            raise GoldenError(f"{fact.id}: expected empty result (0), got {count}")
        return 0
    if fact.kind == "number":
        return float(first[0])
    if fact.kind == "date_range":
        return [str(first[0]), str(first[1])]
    return str(first[0])


def _fact_key(fact: GoldenFact) -> str:
    payload = f"{fact.kind}:{fact.q}:{fact.unit}:{expand(fact.sql)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def compute_golden(
    cases: list[EvalCase],
    db_path: Path = DEFAULT_DB_PATH,
    cache_path: Path | None = DEFAULT_CACHE_PATH,
) -> dict[str, dict[str, Any]]:
    """Return {case_id: {fact_id: value}}; the cache is valid only for the same data fingerprint."""
    fingerprint = data_fingerprint(db_path)
    cache: dict[str, Any] = {}
    if cache_path and fingerprint and cache_path.exists():
        stored = json.loads(cache_path.read_text(encoding="utf-8"))
        if stored.get("fingerprint") == fingerprint:
            cache = stored.get("facts", {})

    conn = open_readonly(db_path, guarded=False)
    try:
        result: dict[str, dict[str, Any]] = {}
        fresh: dict[str, Any] = {}
        for case in cases:
            result[case.case_id] = {}
            for fact in case.golden_facts:
                key = f"{case.case_id}.{fact.id}"
                sql_key = _fact_key(fact)
                hit = cache.get(key)
                if hit and hit["sql"] == sql_key:
                    value = hit["value"]
                else:
                    value = compute_fact(conn, fact)
                fresh[key] = {"sql": sql_key, "value": value}
                result[case.case_id][fact.id] = value
    finally:
        conn.close()

    if cache_path and fingerprint:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps({"fingerprint": fingerprint, "facts": fresh}, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
    return result
