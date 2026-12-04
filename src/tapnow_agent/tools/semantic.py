"""Metric glossary: load from DB and write the canonical registry rows."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class MetricDef:
    metric_key: str
    display_name: str
    aliases: list[str]
    definition: str
    value_type: str
    numerator_sql: str | None
    denominator_sql: str | None
    default_filters: str
    caveats: str
    confusable_with: str | None


METRIC_GLOSSARY: list[MetricDef] = [
    MetricDef(
        "task_volume",
        "任务量",
        ["量", "任务数", "volume", "count"],
        "按 task_id 去重后的任务数",
        "count",
        "COUNT(DISTINCT task_id)",
        None,
        "dedupe_task_id",
        "不去重会虚高",
        None,
    ),
    MetricDef(
        "failure_rate",
        "失败率",
        ["报错率", "失败率", "fail rate", "error rate"],
        "failed / (succeeded + failed)，不含取消；error_code 为空的失败照常计入",
        "ratio",
        "SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END)",
        "SUM(CASE WHEN status IN ('succeeded','failed') THEN 1 ELSE 0 END)",
        "dedupe_task_id",
        "不含用户取消；含取消用 non_success_rate",
        "non_success_rate",
    ),
    MetricDef(
        "non_success_rate",
        "非成功率",
        ["非成功", "含取消失败率"],
        "(failed + canceled) / 全部",
        "ratio",
        "SUM(CASE WHEN status IN ('failed','canceled') THEN 1 ELSE 0 END)",
        "COUNT(*)",
        "dedupe_task_id",
        "与 failure_rate 互为易混指标",
        "failure_rate",
    ),
    MetricDef(
        "timeout_rate",
        "超时率",
        ["超时", "timeout"],
        "error_code = TIMEOUT / (succeeded + failed)",
        "ratio",
        "SUM(CASE WHEN error_code='TIMEOUT' THEN 1 ELSE 0 END)",
        "SUM(CASE WHEN status IN ('succeeded','failed') THEN 1 ELSE 0 END)",
        "dedupe_task_id",
        "",
        None,
    ),
    MetricDef(
        "safety_block_rate",
        "安全拦截率",
        ["安全拦截", "safety", "审核拦截"],
        "error_code LIKE 'SAFETY.%' / (succeeded + failed)",
        "ratio",
        "SUM(CASE WHEN error_code LIKE 'SAFETY.%' THEN 1 ELSE 0 END)",
        "SUM(CASE WHEN status IN ('succeeded','failed') THEN 1 ELSE 0 END)",
        "dedupe_task_id",
        "",
        None,
    ),
    MetricDef(
        "p90_total_ms",
        "总耗时 P90",
        ["慢", "耗时", "延迟", "总耗时", "latency"],
        "成功任务 completed_at − created_at 的 P90（毫秒）",
        "quantile",
        None,
        None,
        "dedupe_task_id;status=succeeded;duration>0",
        "需区分排队与运行",
        None,
    ),
    MetricDef(
        "p90_queue_ms",
        "排队耗时 P90",
        ["排队", "排队耗时", "queue"],
        "started_at − created_at 的 P90（毫秒）",
        "quantile",
        None,
        None,
        "dedupe_task_id;started_at NOT NULL;duration>=0",
        "受套餐并发上限影响",
        None,
    ),
    MetricDef(
        "p90_run_ms",
        "运行耗时 P90",
        ["运行耗时", "推理耗时", "run time"],
        "成功任务 completed_at − started_at 的 P90（毫秒）",
        "quantile",
        None,
        None,
        "dedupe_task_id;status=succeeded;duration>0",
        "",
        None,
    ),
    MetricDef(
        "avg_tapies_per_task",
        "单任务平均消耗",
        ["成本", "消耗", "花费", "单价", "平均 Tapies"],
        "tapies_charged 合计 / 成功任务数",
        "mean",
        "SUM(tapies_charged)",
        "SUM(CASE WHEN status='succeeded' THEN 1 ELSE 0 END)",
        "dedupe_task_id;tapies_charged>=0",
        "与总消耗 total_tapies 存在歧义，需声明",
        "total_tapies",
    ),
    MetricDef(
        "total_tapies",
        "总消耗",
        ["总花费", "总消耗", "总成本"],
        "tapies_charged 合计",
        "sum",
        "SUM(tapies_charged)",
        None,
        "dedupe_task_id;tapies_charged>=0",
        "与 avg_tapies_per_task 互为易混指标",
        "avg_tapies_per_task",
    ),
    MetricDef(
        "retry_rate",
        "重试率",
        ["重试", "retry"],
        "retry_count > 0 的占比",
        "ratio",
        "SUM(CASE WHEN retry_count > 0 THEN 1 ELSE 0 END)",
        "COUNT(*)",
        "dedupe_task_id",
        "",
        None,
    ),
    MetricDef(
        "style_tag_coverage",
        "风格标签覆盖率",
        ["标签覆盖率", "style coverage", "打标覆盖"],
        "style_tag 非空占比",
        "ratio",
        "SUM(CASE WHEN style_tag IS NOT NULL AND style_tag != '' THEN 1 ELSE 0 END)",
        "COUNT(*)",
        "dedupe_task_id",
        "",
        None,
    ),
]


METRIC_KEYS: tuple[str, ...] = tuple(m.metric_key for m in METRIC_GLOSSARY)

_MS_PER_DAY = 86_400_000
_TOTAL_MS = f"(julianday(completed_at) - julianday(created_at)) * {_MS_PER_DAY}"
_QUEUE_MS = f"(julianday(started_at) - julianday(created_at)) * {_MS_PER_DAY}"
_RUN_MS = f"(julianday(completed_at) - julianday(started_at)) * {_MS_PER_DAY}"

# Row filters applied on top of task_id de-duplication; mirrors `default_filters` in the glossary.
ROW_FILTER_SQL: dict[str, str] = {
    "avg_tapies_per_task": "tapies_charged >= 0",
    "total_tapies": "tapies_charged >= 0",
    "p90_total_ms": f"status = 'succeeded' AND {_TOTAL_MS} > 0",
    "p90_queue_ms": f"started_at IS NOT NULL AND {_QUEUE_MS} >= 0",
    "p90_run_ms": f"status = 'succeeded' AND {_RUN_MS} > 0",
}

# Quantile metrics are computed outside SQL: metric_key -> (per-row value SQL, quantile).
QUANTILE_SPEC: dict[str, tuple[str, float]] = {
    "p90_total_ms": (_TOTAL_MS, 90.0),
    "p90_queue_ms": (_QUEUE_MS, 90.0),
    "p90_run_ms": (_RUN_MS, 90.0),
}


def glossary_rows() -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    for m in METRIC_GLOSSARY:
        rows.append(
            (
                m.metric_key,
                m.display_name,
                json.dumps(m.aliases, ensure_ascii=False),
                m.definition,
                m.value_type,
                m.numerator_sql,
                m.denominator_sql,
                m.default_filters,
                m.caveats,
                m.confusable_with,
            )
        )
    return rows


def write_glossary(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS metric_glossary (
            metric_key TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            aliases TEXT NOT NULL,
            definition TEXT NOT NULL,
            value_type TEXT NOT NULL,
            numerator_sql TEXT,
            denominator_sql TEXT,
            default_filters TEXT NOT NULL,
            caveats TEXT NOT NULL,
            confusable_with TEXT
        )
        """
    )
    conn.execute("DELETE FROM metric_glossary")
    conn.executemany(
        """
        INSERT INTO metric_glossary (
            metric_key, display_name, aliases, definition, value_type,
            numerator_sql, denominator_sql, default_filters, caveats, confusable_with
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        glossary_rows(),
    )


def load_glossary(conn: sqlite3.Connection) -> dict[str, MetricDef]:
    cur = conn.execute(
        """
        SELECT metric_key, display_name, aliases, definition, value_type,
               numerator_sql, denominator_sql, default_filters, caveats, confusable_with
        FROM metric_glossary
        """
    )
    out: dict[str, MetricDef] = {}
    for row in cur.fetchall():
        out[row[0]] = MetricDef(
            metric_key=row[0],
            display_name=row[1],
            aliases=json.loads(row[2]),
            definition=row[3],
            value_type=row[4],
            numerator_sql=row[5],
            denominator_sql=row[6],
            default_filters=row[7],
            caveats=row[8],
            confusable_with=row[9],
        )
    return out


def lookup_metric(conn: sqlite3.Connection, term: str) -> list[dict[str, Any]]:
    """Fuzzy match term against metric_key, display_name, and aliases."""
    term_l = term.strip().lower()
    if not term_l:
        return []
    hits: list[dict[str, Any]] = []
    for m in load_glossary(conn).values():
        keys = [m.metric_key.lower(), m.display_name.lower(), *[a.lower() for a in m.aliases]]
        if any(term_l in k or k in term_l for k in keys):
            hits.append(
                {
                    "metric_key": m.metric_key,
                    "display_name": m.display_name,
                    "aliases": m.aliases,
                    "definition": m.definition,
                    "value_type": m.value_type,
                    "caveats": m.caveats,
                    "confusable_with": m.confusable_with,
                    "default_filters": m.default_filters,
                }
            )
    return hits
