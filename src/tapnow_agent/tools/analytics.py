"""Deterministic analysis tools: metric_timeseries and compare_segments (ARCHITECTURE §2.4).

All aggregation, baselines and decomposition happen here; the tools never state a root cause.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from tapnow_agent.config import DATA_END, DATA_START
from tapnow_agent.tools.registry import ToolContext, ToolOutput
from tapnow_agent.tools.semantic import (
    METRIC_KEYS,
    QUANTILE_SPEC,
    ROW_FILTER_SQL,
    MetricDef,
    load_glossary,
)
from tapnow_agent.tools.sql_guard import ToolError

MetricKey = Literal[METRIC_KEYS]  # type: ignore[valid-type]

DIMENSION_SQL: dict[str, str] = {
    "model": "t.model",
    "task_type": "t.task_type",
    "resolution": "t.resolution",
    "trigger_source": "t.trigger_source",
    "canvas_mode": "t.canvas_mode",
    "error_code": "t.error_code",
    "status": "t.status",
    "is_draft": "t.is_draft",
    "plan": "u.plan",
    "acquisition_channel": "u.acquisition_channel",
}
DimensionKey = Literal[tuple(DIMENSION_SQL)]  # type: ignore[valid-type]

NULL_LABEL = "(null)"
BASELINE_DAYS = 28
MIN_BASELINE_DAYS = 7
TOP_SEGMENTS = 10

_FROM_DEDUP = (
    "FROM generation_tasks t JOIN users u ON u.user_id = t.user_id "
    "WHERE t.rowid IN (SELECT MIN(rowid) FROM generation_tasks GROUP BY task_id)"
)


class Filters(BaseModel):
    """Equality filters; use the value "(null)" to match NULL (e.g. error_code)."""

    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    model: str | None = None
    task_type: str | None = None
    resolution: str | None = None
    trigger_source: str | None = None
    canvas_mode: str | None = None
    error_code: str | None = Field(
        default=None, description='错误码；传 "(null)" 可匹配 error_code 为空的记录'
    )
    status: str | None = None
    is_draft: str | None = Field(default=None, description='"0" or "1"')
    plan: str | None = None
    acquisition_channel: str | None = None

    def active(self) -> dict[str, str]:
        return {k: v for k, v in self.model_dump().items() if v is not None}


def validate_date(value: str) -> str:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"日期 {value!r} 不是 YYYY-MM-DD 格式") from exc
    if not (date.fromisoformat(DATA_START) <= parsed <= date.fromisoformat(DATA_END)):
        raise ValueError(f"日期 {value} 超出数据范围 {DATA_START} 至 {DATA_END}")
    return value


class _DateRange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @staticmethod
    def check_order(start: str, end: str, label: str) -> None:
        if start > end:
            raise ValueError(f"{label} 的起始日期晚于结束日期")


class MetricTimeseriesParams(_DateRange):
    metric: MetricKey = Field(description="指标键，见 lookup_metric")
    start_date: str = Field(description="起始日期 YYYY-MM-DD（含）")
    end_date: str = Field(description="结束日期 YYYY-MM-DD（含）")
    filters: Filters | None = Field(
        default=None,
        description='等值过滤（可选）；某列为空时传 "(null)"，如 {"error_code": "(null)"}',
    )

    _v = field_validator("start_date", "end_date")(validate_date)

    @model_validator(mode="after")
    def _order(self) -> MetricTimeseriesParams:
        self.check_order(self.start_date, self.end_date, "日期范围")
        return self


class CompareSegmentsParams(_DateRange):
    metric: MetricKey = Field(description="指标键，见 lookup_metric")
    target_start: str = Field(description="目标窗口起始日期（含）")
    target_end: str = Field(description="目标窗口结束日期（含）")
    baseline_start: str = Field(description="基线窗口起始日期（含）")
    baseline_end: str = Field(description="基线窗口结束日期（含）")
    dimension: DimensionKey = Field(description="按哪个维度拆分，一次只拆一个")
    filters: Filters | None = Field(
        default=None,
        description='在已选切片内继续下钻（可选）；空值用 "(null)"，如 {"error_code": "(null)"}',
    )

    _v = field_validator("target_start", "target_end", "baseline_start", "baseline_end")(
        validate_date
    )

    @model_validator(mode="after")
    def _order(self) -> CompareSegmentsParams:
        self.check_order(self.target_start, self.target_end, "目标窗口")
        self.check_order(self.baseline_start, self.baseline_end, "基线窗口")
        return self


@dataclass
class Agg:
    num: float | None
    den: float | None
    n: int
    value: float | None
    values: list[float] | None = None


def _round(x: float | None, nd: int = 4) -> float | None:
    return None if x is None else round(float(x), nd)


def _where_filters(filters: dict[str, str]) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    for key, val in filters.items():
        col = DIMENSION_SQL[key]
        if val == NULL_LABEL:
            clauses.append(f"{col} IS NULL")
        else:
            clauses.append(f"CAST({col} AS TEXT) = ?")
            params.append(val)
    return (" AND " + " AND ".join(clauses)) if clauses else "", params


def _metric(ctx: ToolContext, key: str) -> MetricDef:
    glossary = load_glossary(ctx.schema_conn)
    if key not in glossary:
        raise ToolError(
            "invalid_args", f"未知指标：{key}", retryable=True, hint="调用 lookup_metric"
        )
    return glossary[key]


def _from_value(metric: MetricDef, num: float | None, den: float | None) -> float | None:
    if metric.value_type in {"ratio", "mean"}:
        return None if not den else (num or 0.0) / den
    return num


def aggregate(
    ctx: ToolContext,
    metric: MetricDef,
    seg_sql: str,
    start: str,
    end: str,
    filters: dict[str, str],
) -> tuple[dict[str, Agg], Agg]:
    """Per-segment aggregates plus the pooled total for one metric over [start, end]."""
    where_f, params_f = _where_filters(filters)
    row_filter = ROW_FILTER_SQL.get(metric.metric_key)
    where = f" AND t.created_date BETWEEN ? AND ?{where_f}" + (
        f" AND ({row_filter})" if row_filter else ""
    )
    params: list[Any] = [start, end, *params_f]

    if metric.metric_key in QUANTILE_SPEC:
        value_sql, q = QUANTILE_SPEC[metric.metric_key]
        rows = ctx.query(
            f"SELECT {seg_sql} AS seg, {value_sql} AS v {_FROM_DEDUP}{where}", tuple(params)
        )
        buckets: dict[str, list[float]] = defaultdict(list)
        for r in rows:
            buckets[str(r["seg"])].append(float(r["v"]))
        segs = {
            k: Agg(None, None, len(v), float(np.percentile(v, q)), v) for k, v in buckets.items()
        }
        pooled = [x for v in buckets.values() for x in v]
        total = Agg(
            None, None, len(pooled), float(np.percentile(pooled, q)) if pooled else None, pooled
        )
        return segs, total

    den_sql = metric.denominator_sql or "NULL"
    rows = ctx.query(
        f"SELECT {seg_sql} AS seg, {metric.numerator_sql} AS num, {den_sql} AS den, COUNT(*) AS n "
        f"{_FROM_DEDUP}{where} GROUP BY seg",
        tuple(params),
    )
    segs = {}
    for r in rows:
        num, den = r["num"], r["den"]
        segs[str(r["seg"])] = Agg(num, den, int(r["n"]), _from_value(metric, num, den))
    tot_num = sum(a.num or 0.0 for a in segs.values())
    tot_den = sum(a.den or 0.0 for a in segs.values())
    total = Agg(
        tot_num, tot_den, sum(a.n for a in segs.values()), _from_value(metric, tot_num, tot_den)
    )
    return segs, total


def _median_mad(values: list[float]) -> tuple[float, float]:
    med = float(np.median(values))
    return med, float(np.median([abs(v - med) for v in values]))


def metric_timeseries(ctx: ToolContext, p: MetricTimeseriesParams) -> ToolOutput:
    metric = _metric(ctx, p.metric)
    filters = p.filters.active() if p.filters else {}
    seg_sql = "t.created_date"
    days, _ = aggregate(ctx, metric, seg_sql, p.start_date, p.end_date, filters)

    start = date.fromisoformat(p.start_date)
    b_start = max(start - timedelta(days=BASELINE_DAYS), date.fromisoformat(DATA_START))
    b_end = start - timedelta(days=1)
    baseline: dict[str, Any] | None = None
    median = mad = None
    if b_start <= b_end:
        base_days, _ = aggregate(
            ctx, metric, seg_sql, b_start.isoformat(), b_end.isoformat(), filters
        )
        base_vals = [a.value for a in base_days.values() if a.value is not None]
        if len(base_vals) >= MIN_BASELINE_DAYS:
            median, mad = _median_mad(base_vals)
            baseline = {
                "start": b_start.isoformat(),
                "end": b_end.isoformat(),
                "days": len(base_vals),
                "median": _round(median),
                "mad": _round(mad),
            }

    scale = None if mad is None or mad == 0 else 1.4826 * mad
    rows: list[dict[str, Any]] = []
    anomalous: list[str] = []
    for d in sorted(days):
        agg = days[d]
        z = None
        if agg.value is not None and median is not None and scale is not None:
            z = (agg.value - median) / scale
            if abs(z) >= 3:
                anomalous.append(d)
        rows.append({"date": d, "value": _round(agg.value), "n": agg.n, "z": _round(z, 2)})

    partial = [
        r["created_date"]
        for r in ctx.query(
            "SELECT created_date FROM partition_status "
            "WHERE load_status = 'partial' AND created_date BETWEEN ? AND ?",
            (p.start_date, p.end_date),
        )
    ]
    data = {
        "metric": p.metric,
        "value_type": metric.value_type,
        "range": [p.start_date, p.end_date],
        "filters": filters,
        "baseline": baseline,
        "days": rows,
        "anomalous_dates": anomalous,
        "partial_dates": partial,
    }
    return ToolOutput(data=data, row_count=len(rows))


def _kitagawa(
    base: dict[str, Agg], target: dict[str, Agg]
) -> tuple[dict[str, tuple[float, float]], float, float]:
    """Per-segment (rate_effect, structure_effect) and their totals; sums to the total change."""
    base_den = sum(a.den or 0.0 for a in base.values())
    target_den = sum(a.den or 0.0 for a in target.values())
    effects: dict[str, tuple[float, float]] = {}
    for key in set(base) | set(target):
        b, t = base.get(key), target.get(key)
        w0 = (b.den or 0.0) / base_den if b and base_den else 0.0
        w1 = (t.den or 0.0) / target_den if t and target_den else 0.0
        r0 = (b.value or 0.0) if b and b.den else 0.0
        r1 = (t.value or 0.0) if t and t.den else 0.0
        effects[key] = ((r1 - r0) * (w0 + w1) / 2, (w1 - w0) * (r0 + r1) / 2)
    return effects, sum(e[0] for e in effects.values()), sum(e[1] for e in effects.values())


def _share(metric: MetricDef, agg: Agg | None, total: float) -> float | None:
    if agg is None or not total:
        return None
    if metric.value_type in {"ratio", "mean"}:
        return (agg.den or 0.0) / total
    if metric.value_type in {"count", "sum"}:
        return (agg.num or 0.0) / total
    return agg.n / total


def compare_segments(ctx: ToolContext, p: CompareSegmentsParams) -> ToolOutput:
    metric = _metric(ctx, p.metric)
    filters = p.filters.active() if p.filters else {}
    seg_sql = f"COALESCE(CAST({DIMENSION_SQL[p.dimension]} AS TEXT), '{NULL_LABEL}')"
    base, base_total = aggregate(ctx, metric, seg_sql, p.baseline_start, p.baseline_end, filters)
    target, target_total = aggregate(ctx, metric, seg_sql, p.target_start, p.target_end, filters)

    vt = metric.value_type
    decomposition = (
        "kitagawa" if vt in {"ratio", "mean"} else "additive" if vt in {"count", "sum"} else "none"
    )
    effects: dict[str, tuple[float, float]] = {}
    rate_total = struct_total = None
    if decomposition == "kitagawa":
        effects, rate_total, struct_total = _kitagawa(base, target)

    if vt in {"ratio", "mean"}:
        base_pool, target_pool = base_total.den or 0.0, target_total.den or 0.0
    elif vt in {"count", "sum"}:
        base_pool, target_pool = base_total.num or 0.0, target_total.num or 0.0
    else:
        base_pool, target_pool = float(base_total.n), float(target_total.n)

    segments: list[dict[str, Any]] = []
    for key in set(base) | set(target):
        b, t = base.get(key), target.get(key)
        bv = b.value if b else None
        tv = t.value if t else None
        change = None if bv is None or tv is None else tv - bv
        if decomposition == "additive":
            change = (tv or 0.0) - (bv or 0.0)
        rate_e, struct_e = effects.get(key, (None, None))
        contribution = (
            (rate_e or 0.0) + (struct_e or 0.0)
            if decomposition == "kitagawa"
            else (change if decomposition == "additive" else None)
        )
        segments.append(
            {
                "value": key,
                "baseline_n": b.n if b else 0,
                "target_n": t.n if t else 0,
                "baseline_share": _round(_share(metric, b, base_pool)),
                "target_share": _round(_share(metric, t, target_pool)),
                "baseline_value": _round(bv),
                "target_value": _round(tv),
                "change": _round(change),
                "rate_effect": _round(rate_e),
                "structure_effect": _round(struct_e),
                "contribution": _round(contribution),
                "only_in": "target" if b is None else "baseline" if t is None else None,
                "_rank": abs(contribution if contribution is not None else (change or 0.0)),
            }
        )
    segments.sort(key=lambda s: s["_rank"], reverse=True)
    top = segments[:TOP_SEGMENTS]
    for s in top:
        s.pop("_rank")

    total_change = (
        None
        if base_total.value is None or target_total.value is None
        else target_total.value - base_total.value
    )
    data = {
        "metric": p.metric,
        "value_type": vt,
        "dimension": p.dimension,
        "filters": filters,
        "baseline": {"start": p.baseline_start, "end": p.baseline_end},
        "target": {"start": p.target_start, "end": p.target_end},
        "decomposition": decomposition,
        "total": {
            "baseline_value": _round(base_total.value),
            "target_value": _round(target_total.value),
            "change": _round(total_change),
            "rate_effect": _round(rate_total),
            "structure_effect": _round(struct_total),
        },
        "segments_total": len(segments),
        "segments": top,
    }
    return ToolOutput(data=data, row_count=len(top), truncated=len(segments) > len(top))
