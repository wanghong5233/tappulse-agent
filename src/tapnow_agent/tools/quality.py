"""profile_data_quality: duplicates, illegal values, missingness, partition freshness."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from tapnow_agent.config import DATA_END, DATA_START
from tapnow_agent.tools.analytics import validate_date
from tapnow_agent.tools.registry import ToolContext, ToolOutput

PROFILE_COLUMNS = (
    "error_code",
    "style_tag",
    "started_at",
    "completed_at",
    "duration_s",
    "tapies_charged",
    "retry_count",
)
ProfileColumn = Literal[PROFILE_COLUMNS]  # type: ignore[valid-type]


class ProfileDataQualityParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_date: str | None = Field(default=None, description="起始日期，缺省为数据起点")
    end_date: str | None = Field(default=None, description="结束日期，缺省为数据终点")
    columns: list[ProfileColumn] | None = Field(
        default=None,
        description="仅用于筛选缺失率统计列；重复 task_id 始终自动检查，无需传 task_id",
    )

    @field_validator("start_date", "end_date")
    @classmethod
    def _date(cls, v: str | None) -> str | None:
        return None if v is None else validate_date(v)

    @model_validator(mode="after")
    def _order(self) -> ProfileDataQualityParams:
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("日期范围的起始日期晚于结束日期")
        return self


def _rate(num: int | None, den: int | None) -> float | None:
    return round((num or 0) / den, 4) if den else None


def profile_data_quality(ctx: ToolContext, p: ProfileDataQualityParams) -> ToolOutput:
    start = p.start_date or DATA_START
    end = p.end_date or DATA_END
    columns = list(p.columns or PROFILE_COLUMNS)
    span = (start, end)

    # A duplicate copy is any row that is not the first row of its task_id.
    copy_rows = ctx.query(
        """
        SELECT created_date, COUNT(*) AS duplicate_copies FROM generation_tasks
        WHERE rowid NOT IN (SELECT MIN(rowid) FROM generation_tasks GROUP BY task_id)
          AND created_date BETWEEN ? AND ?
        GROUP BY created_date ORDER BY created_date
        """,
        span,
    )
    scope = ctx.query(
        """
        SELECT COUNT(*) AS total_rows, COUNT(DISTINCT task_id) AS distinct_tasks,
          SUM(CASE WHEN tapies_charged < 0 THEN 1 ELSE 0 END) AS negative_tapies,
          SUM(CASE WHEN started_at IS NOT NULL AND completed_at IS NOT NULL
                    AND completed_at < started_at THEN 1 ELSE 0 END) AS reversed_timestamps
        FROM generation_tasks WHERE created_date BETWEEN ? AND ?
        """,
        span,
    )[0]

    missing: dict[str, float | None] = {}
    total = scope["total_rows"]
    for col in columns:
        row = ctx.query(
            f"SELECT SUM(CASE WHEN {col} IS NULL OR {col} = '' THEN 1 ELSE 0 END) AS m "
            "FROM generation_tasks WHERE created_date BETWEEN ? AND ?",
            span,
        )[0]
        missing[col] = _rate(row["m"], total)

    failed = ctx.query(
        """
        SELECT COUNT(*) AS failed,
          SUM(CASE WHEN error_code IS NULL THEN 1 ELSE 0 END) AS null_code
        FROM generation_tasks WHERE status = 'failed' AND created_date BETWEEN ? AND ?
        """,
        span,
    )[0]
    failed_dedup = ctx.query(
        """
        SELECT COUNT(*) AS failed,
          SUM(CASE WHEN error_code IS NULL THEN 1 ELSE 0 END) AS null_code
        FROM generation_tasks
        WHERE rowid IN (SELECT MIN(rowid) FROM generation_tasks GROUP BY task_id)
          AND status = 'failed' AND created_date BETWEEN ? AND ?
        """,
        span,
    )[0]
    coverage = ctx.query(
        """
        SELECT task_type, COUNT(*) AS rows_n,
          SUM(CASE WHEN style_tag IS NOT NULL AND style_tag != '' THEN 1 ELSE 0 END) AS tagged
        FROM generation_tasks WHERE created_date BETWEEN ? AND ?
        GROUP BY task_type ORDER BY task_type
        """,
        span,
    )
    partitions = ctx.query(
        """
        SELECT created_date, load_status, loaded_rows FROM partition_status
        WHERE load_status != 'complete' AND created_date BETWEEN ? AND ?
        ORDER BY created_date
        """,
        span,
    )

    data: dict[str, Any] = {
        "range": [start, end],
        "total_rows": total,
        "distinct_task_ids": scope["distinct_tasks"],
        "duplicate_copies_by_day": [dict(r) for r in copy_rows],
        "negative_tapies_rows": scope["negative_tapies"],
        "reversed_timestamp_rows": scope["reversed_timestamps"],
        "missing_rate_by_column": missing,
        "failed_rows": failed["failed"],
        "failed_with_null_error_code_rate": _rate(failed["null_code"], failed["failed"]),
        "failed_distinct_tasks": failed_dedup["failed"],
        "failed_distinct_null_error_code_rate": _rate(
            failed_dedup["null_code"], failed_dedup["failed"]
        ),
        "style_tag_coverage_by_task_type": [
            {
                "task_type": r["task_type"],
                "coverage": _rate(r["tagged"], r["rows_n"]),
                "rows": r["rows_n"],
            }
            for r in coverage
        ],
        "non_complete_partitions": [dict(r) for r in partitions],
    }
    n = len(copy_rows) + len(coverage) + len(partitions)
    return ToolOutput(data=data, row_count=n)
