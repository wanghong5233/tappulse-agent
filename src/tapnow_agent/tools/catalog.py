"""Schema lookup, metric lookup and free-form read-only SQL, plus the default tool registry."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from tapnow_agent.config import (
    AS_OF_DATE,
    DATA_END,
    DATA_SNAPSHOT_AT,
    DATA_START,
    DEFAULT_DB_PATH,
)
from tapnow_agent.permissions import PermissionIssue, PermissionLevel
from tapnow_agent.tools.analytics import (
    CompareSegmentsParams,
    MetricTimeseriesParams,
    compare_segments,
    metric_timeseries,
)
from tapnow_agent.tools.quality import ProfileDataQualityParams, profile_data_quality
from tapnow_agent.tools.registry import Registry, Tool, ToolContext, ToolOutput
from tapnow_agent.tools.semantic import lookup_metric as lookup_metric_rows
from tapnow_agent.tools.sql_guard import READ_ONLY_HINT, detect_write_keyword, run_select

_TABLES = ("generation_tasks", "users", "model_pricing", "change_log", "partition_status")
_ENUM_COLUMNS = (
    "model",
    "task_type",
    "resolution",
    "trigger_source",
    "canvas_mode",
    "error_code",
    "status",
    "is_draft",
)
_USER_ENUM_COLUMNS = ("plan", "acquisition_channel")
_JOIN_KEYS = [
    "generation_tasks.user_id = users.user_id",
    "generation_tasks.model + resolution = model_pricing.model + resolution",
    "generation_tasks.created_date = partition_status.created_date",
]


class _Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LookupMetricParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    term: str = Field(min_length=1, description="指标名或口语说法，例如“失败率”“慢”“成本”")


class RunSqlParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sql: str = Field(min_length=1, description="单条 SELECT 或 WITH 查询（SQLite 方言）")


def get_schema(ctx: ToolContext, _p: _Empty) -> ToolOutput:
    conn = ctx.schema_conn
    ctx.executed_sql.append("-- introspection: sqlite_master / pragma_table_info / DISTINCT enums")
    tables: dict[str, str] = {}
    for name in _TABLES:
        cols = conn.execute("SELECT name, type FROM pragma_table_info(?)", (name,)).fetchall()
        tables[name] = ", ".join(f"{c[0]} {c[1]}" for c in cols)

    enums: dict[str, list[str]] = {}
    for col in _ENUM_COLUMNS:
        vals = conn.execute(f"SELECT DISTINCT {col} FROM generation_tasks ORDER BY 1").fetchall()
        enums[col] = [str(v[0]) if v[0] is not None else "(null)" for v in vals]
    for col in _USER_ENUM_COLUMNS:
        vals = conn.execute(f"SELECT DISTINCT {col} FROM users ORDER BY 1").fetchall()
        enums[col] = [str(v[0]) for v in vals]

    change_log = [
        dict(
            zip(
                ("event_id", "event_time", "change_type", "model", "scope", "rollout_pct", "note"),
                r,
            )
        )
        for r in conn.execute(
            "SELECT event_id, event_time, change_type, model, scope, rollout_pct, note "
            "FROM change_log ORDER BY event_time"
        )
    ]
    pricing = [
        list(r)
        for r in conn.execute(
            "SELECT model, resolution, billing_unit, tapies_rate FROM model_pricing "
            "ORDER BY model, resolution"
        )
    ]
    partial = [
        {"created_date": r[0], "load_status": r[1], "loaded_rows": r[2]}
        for r in conn.execute(
            "SELECT created_date, load_status, loaded_rows FROM partition_status "
            "WHERE load_status != 'complete' ORDER BY created_date"
        )
    ]
    data: dict[str, Any] = {
        "as_of_date": AS_OF_DATE,
        "snapshot_at": DATA_SNAPSHOT_AT,
        "data_range": [DATA_START, DATA_END],
        "tables": tables,
        "join_keys": _JOIN_KEYS,
        "enums": enums,
        "change_log": change_log,
        "model_pricing_columns": ["model", "resolution", "billing_unit", "tapies_rate"],
        "model_pricing": pricing,
        "non_complete_partitions": partial,
    }
    return ToolOutput(data=data, row_count=len(change_log) + len(pricing) + len(partial))


def lookup_metric(ctx: ToolContext, p: LookupMetricParams) -> ToolOutput:
    ctx.executed_sql.append("-- lookup: metric_glossary")
    hits = lookup_metric_rows(ctx.schema_conn, p.term)
    data: dict[str, Any] = {"matches": hits}
    if not hits:
        data["note"] = "没有匹配的指标"
        data["available_metric_keys"] = [
            r[0] for r in ctx.schema_conn.execute("SELECT metric_key FROM metric_glossary")
        ]
    return ToolOutput(data=data, row_count=len(hits))


def _tidy(value: Any) -> Any:
    return round(value, 4) if isinstance(value, float) else value


def run_sql(ctx: ToolContext, p: RunSqlParams) -> ToolOutput:
    result = run_select(ctx.conn, p.sql)
    ctx.executed_sql.append(result.executed_sql)
    rows = [[_tidy(v) for v in row] for row in result.rows]
    data: dict[str, Any] = {"columns": result.columns, "rows": rows}
    if not rows:
        data["note"] = "无匹配记录"
    return ToolOutput(data=data, row_count=len(rows), truncated=result.truncated)


def _inspect_sql_args(args: dict[str, Any]) -> PermissionIssue | None:
    sql = args.get("sql")
    if not isinstance(sql, str):
        return None
    blocked = detect_write_keyword(sql)
    if blocked is None:
        return None
    return PermissionIssue("sql_readonly", f"不允许 {blocked} 操作", READ_ONLY_HINT)


TOOLS: list[Tool] = [
    Tool(
        "get_schema",
        "返回表结构、枚举取值、表间关联键、数据日期范围、抽取时间与 AS_OF_DATE，以及变更记录、"
        "价目表和未完整入库的分区。何时调用：会话中第一次需要列名、枚举值、变更记录或数据新鲜度。"
        "何时不该调用：本会话已调用且结果仍在上下文中。",
        _Empty,
        get_schema,
        permission=PermissionLevel.READ_ONLY,
        pin_in_context=True,
    ),
    Tool(
        "lookup_metric",
        "按口语说法或指标名查官方指标口径：定义、默认过滤、注意事项、易混指标。"
        "何时调用：用户用了口语指标词（失败率、慢、成本），或下结论前需要确认口径。"
        "何时不该调用：用户已给出精确口径。",
        LookupMetricParams,
        lookup_metric,
        permission=PermissionLevel.READ_ONLY,
        pin_in_context=True,
    ),
    Tool(
        "run_sql",
        "对 SQLite 库执行单条只读 SELECT/WITH 查询，最多返回 30 行；写操作一律被拒绝。"
        "直接查询原始表时，指标口径以 lookup_metric 为准。"
        "何时调用：精确取数、筛选、排行、明细核对、指标注册表未覆盖的问题。"
        "何时不该调用：metric_timeseries / compare_segments 能完成的时序与切分对比；任何写操作。",
        RunSqlParams,
        run_sql,
        permission=PermissionLevel.READ_ONLY,
        arg_inspector=_inspect_sql_args,
    ),
    Tool(
        "metric_timeseries",
        "按日返回指标值与样本量；基线为起始日前 28 天的中位数与 MAD，给出每日稳健 z 分数、"
        "|z|≥3 的日期，以及区间内未完整入库的日期。已按指标口径去重与过滤。"
        "何时调用：判断是否异常、何时开始、幅度多大。"
        "何时不该调用：单日取数（用 run_sql）。区间超过 30 天时按日明细会被截断，建议分段查询。",
        MetricTimeseriesParams,
        metric_timeseries,
    ),
    Tool(
        "compare_segments",
        "比较目标窗口与基线窗口，按一个维度拆分，返回各取值的样本量、占比、指标值与变化，"
        "并把比率类指标的总变化分解为组内率效应与结构效应，按贡献取前 10。"
        "只拆一个维度；在某个取值内继续拆，请用 filters 指定该取值后换一个维度再调用。"
        "何时调用：已确定异常窗口后，判断哪个维度、哪个取值主导变化。"
        "何时不该调用：尚未确认时间窗时。",
        CompareSegmentsParams,
        compare_segments,
    ),
    Tool(
        "profile_data_quality",
        "数据体检：重复记录、非法值（负扣费、时间戳倒序）、各列缺失率、失败记录中错误码为空的占比、"
        "按任务类型的标签覆盖率、分区入库状态。"
        "何时调用：用户要求体检或覆盖率审计；分析中出现可疑数值（量突增或骤降、负值）。"
        "何时不该调用：与数据质量无关的直接查询。",
        ProfileDataQualityParams,
        profile_data_quality,
    ),
]


def build_registry(db_path: Path = DEFAULT_DB_PATH) -> Registry:
    return Registry(list(TOOLS), db_path)
