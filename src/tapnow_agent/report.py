"""Markdown report and charts drawn only from trace tool results (ARCHITECTURE §2.8)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from tapnow_agent.config import RESULT_MAX_ROWS

_CITED = re.compile(r"\[(S\d+)\]")
_ROW_KEYS = ("days", "segments", "matches")


def timeseries_series(result_data: dict[str, Any]) -> dict[str, Any]:
    """Line, median±MAD band and marked days. The tool stores median and MAD, not z-edges."""
    days = [row for row in (result_data.get("days") or []) if isinstance(row, dict)]
    dates = [row.get("date") for row in days]
    values = [row.get("value") for row in days]
    baseline = result_data.get("baseline")
    median = mad = low = high = None
    if isinstance(baseline, dict):
        median = baseline.get("median")
        mad = baseline.get("mad")
        if median is not None and mad is not None:
            low = median - mad
            high = median + mad
    anomalous = list(result_data.get("anomalous_dates") or [])
    marked = {day for day in anomalous}
    anomalies = [
        {"date": date, "value": value} for date, value in zip(dates, values) if date in marked
    ]
    return {
        "dates": dates,
        "values": values,
        "baseline_median": median,
        "baseline_mad": mad,
        "baseline_low": low,
        "baseline_high": high,
        "anomalous_dates": anomalous,
        "anomalies": anomalies,
    }


def contribution_bars(result_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Rate effect, structure effect and contribution, in the tool's segment order."""
    bars: list[dict[str, Any]] = []
    for segment in result_data.get("segments") or []:
        if not isinstance(segment, dict):
            continue
        bars.append(
            {
                "segment": segment.get("value"),
                "rate_effect": segment.get("rate_effect"),
                "structure_effect": segment.get("structure_effect"),
                "contribution": segment.get("contribution"),
            }
        )
    return bars


def build_report(record: dict[str, Any], out_dir: Path) -> Path:
    import matplotlib

    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    out_dir.mkdir(parents=True, exist_ok=True)
    charts = _draw_charts(plt, record, out_dir)
    text = _markdown(record, charts)
    path = out_dir / "report.md"
    path.write_text(text, encoding="utf-8")
    return path


def _draw_charts(plt: Any, record: dict[str, Any], out_dir: Path) -> list[tuple[int, str, str]]:
    charts: list[tuple[int, str, str]] = []
    for span in record.get("spans") or []:
        if span.get("kind") != "execute_tool":
            continue
        attrs = span.get("attributes") or {}
        if attrs.get("tapnow.tool.ok") is not True:
            continue
        data = _result_data(span)
        if data is None:
            continue
        name = attrs.get("gen_ai.tool.name")
        step_id = str(attrs.get("tapnow.step_id") or "step")
        turn = int(span.get("turn_index") or 0)
        token = _file_token(step_id)
        if name == "metric_timeseries":
            filename = f"timeseries_{token}.png"
            _plot_timeseries(plt, data, out_dir / filename, step_id)
            charts.append((turn, f"{step_id} 时序", filename))
        elif name == "compare_segments":
            filename = f"segments_{token}.png"
            _plot_segments(plt, data, out_dir / filename, step_id)
            charts.append((turn, f"{step_id} 贡献", filename))
    return charts


def _plot_timeseries(plt: Any, data: dict[str, Any], path: Path, step_id: str) -> None:
    series = timeseries_series(data)
    fig, ax = plt.subplots(figsize=(9, 4.5))
    try:
        ax.plot(
            series["dates"],
            [_gap(value) for value in series["values"]],
            marker="o",
            label="指标值",
        )
        low, high = series["baseline_low"], series["baseline_high"]
        if low is not None and high is not None and low != high:
            ax.axhspan(low, high, color="C0", alpha=0.15, label="基线带")
        if series["baseline_median"] is not None:
            ax.axhline(series["baseline_median"], color="C0", linestyle="--", label="基线中位数")
        points = [point for point in series["anomalies"] if point["value"] is not None]
        if points:
            ax.scatter(
                [point["date"] for point in points],
                [point["value"] for point in points],
                color="C3",
                zorder=3,
                label="异常日",
            )
        ax.set_title(str(data.get("metric") or step_id))
        ax.set_xlabel("日期")
        ax.set_ylabel("值")
        ax.legend()
        fig.autofmt_xdate()
        fig.tight_layout()
        fig.savefig(path, dpi=120)
    finally:
        plt.close(fig)


def _plot_segments(plt: Any, data: dict[str, Any], path: Path, step_id: str) -> None:
    bars = contribution_bars(data)
    fig, ax = plt.subplots(figsize=(8, max(3.0, 0.45 * max(len(bars), 1))))
    try:
        labels = [str(bar["segment"]) for bar in bars]
        has_effect = any(
            bar["rate_effect"] is not None or bar["structure_effect"] is not None for bar in bars
        )
        if has_effect:
            _paired_effects(ax, bars)
        else:
            ys, vals = _present(bars, "contribution")
            if ys:
                ax.barh(ys, vals, label="贡献")
        if labels:
            ax.set_yticks(list(range(len(labels))), labels)
        ax.axvline(0, color="black", linewidth=0.6)
        title = f"{data.get('metric') or step_id} · {data.get('dimension') or ''}".rstrip(" ·")
        ax.set_title(title)
        ax.set_xlabel("贡献")
        ax.legend()
        fig.tight_layout()
        fig.savefig(path, dpi=120)
    finally:
        plt.close(fig)


def _paired_effects(ax: Any, bars: list[dict[str, Any]]) -> None:
    rate_y, rate_v = _present(bars, "rate_effect", offset=-0.2)
    struct_y, struct_v = _present(bars, "structure_effect", offset=0.2)
    if rate_y:
        ax.barh(rate_y, rate_v, height=0.4, label="率效应")
    if struct_y:
        ax.barh(struct_y, struct_v, height=0.4, label="结构效应")


def _present(
    bars: list[dict[str, Any]], key: str, offset: float = 0.0
) -> tuple[list[float], list[Any]]:
    positions: list[float] = []
    values: list[Any] = []
    for index, bar in enumerate(bars):
        if bar[key] is not None:
            positions.append(index + offset)
            values.append(bar[key])
    return positions, values


def _gap(value: Any) -> float:
    if value is None:
        return float("nan")
    return float(value)


def _markdown(record: dict[str, Any], charts: list[tuple[int, str, str]]) -> str:
    by_turn: dict[int, list[tuple[str, str]]] = {}
    for turn, caption, filename in charts:
        by_turn.setdefault(turn, []).append((caption, filename))
    steps = _steps(record)
    lines = [f"# {record.get('trace_id')}", ""]
    seen_turns: set[int] = set()
    for turn in record.get("turns") or []:
        turn_index = int(turn.get("turn_index") or 0)
        seen_turns.add(turn_index)
        answer = str(turn.get("final_output") or "")
        lines += [
            f"## 第 {turn_index} 轮",
            "",
            "**问题**",
            "",
            str(turn.get("user_input") or ""),
            "",
            "**回答**",
            "",
            answer,
            "",
        ]
        for step_id in _cited(answer):
            lines += [f"**{step_id}**", "", _step_table(steps.get(step_id)), ""]
        for caption, filename in by_turn.get(turn_index, []):
            lines += [f"![{caption}]({filename})", ""]
    for turn, caption, filename in charts:
        if turn not in seen_turns:
            lines += [f"![{caption}]({filename})", ""]
    return "\n".join(lines).rstrip() + "\n"


def _cited(answer: str) -> list[str]:
    seen: list[str] = []
    for match in _CITED.finditer(answer):
        step_id = match.group(1)
        if step_id not in seen:
            seen.append(step_id)
    return seen


def _steps(record: dict[str, Any]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for span in record.get("spans") or []:
        if span.get("kind") != "execute_tool":
            continue
        step_id = (span.get("attributes") or {}).get("tapnow.step_id")
        if isinstance(step_id, str):
            found[step_id] = span
    return found


def _step_table(span: dict[str, Any] | None) -> str:
    if span is None:
        return "（轨迹中没有该步骤）"
    data = _result_data(span)
    if data is None:
        return "（无数据行）"
    headers, rows = _table_body(data)
    if not headers:
        return "（无数据行）"
    width = len(headers)
    body = []
    for row in rows[:RESULT_MAX_ROWS]:
        cells = list(row) + [""] * width
        body.append([_cell(cells[index]) for index in range(width)])
    head = "| " + " | ".join(_cell(header) for header in headers) + " |"
    rule = "| " + " | ".join("---" for _ in headers) + " |"
    rendered = [head, rule]
    rendered.extend("| " + " | ".join(row) + " |" for row in body)
    return "\n".join(rendered)


def _table_body(data: dict[str, Any]) -> tuple[list[Any], list[list[Any]]]:
    columns = data.get("columns")
    rows = data.get("rows")
    if isinstance(columns, list) and isinstance(rows, list):
        table_rows = [list(row) if isinstance(row, (list, tuple)) else [row] for row in rows]
        return list(columns), table_rows
    for key in _ROW_KEYS:
        extracted = _dict_rows(data.get(key))
        if extracted is not None:
            return extracted
    for value in data.values():
        extracted = _dict_rows(value)
        if extracted is not None:
            return extracted
    scalars = [(key, value) for key, value in data.items() if not isinstance(value, (dict, list))]
    return ["field", "value"], [[key, value] for key, value in scalars]


def _dict_rows(value: Any) -> tuple[list[Any], list[list[Any]]] | None:
    if not isinstance(value, list) or not value or not isinstance(value[0], dict):
        return None
    headers = list(value[0].keys())
    rows = [[row.get(header) for header in headers] for row in value if isinstance(row, dict)]
    return headers, rows


def _result_data(span: dict[str, Any]) -> dict[str, Any] | None:
    raw = (span.get("attributes") or {}).get("gen_ai.tool.call.result")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    data = parsed.get("data")
    return data if isinstance(data, dict) else None


def _cell(value: Any) -> str:
    if value is None:
        return ""
    return str(value).replace("\n", " ").replace("|", "\\|")


def _file_token(step_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", step_id)
    return cleaned or "step"
