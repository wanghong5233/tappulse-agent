"""Markdown report and charts drawn only from trace tool results (ARCHITECTURE §2.8)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from tapnow_agent.config import RESULT_MAX_ROWS

_CITED = re.compile(r"\[(S\d+)\]")
_ROW_KEYS = ("days", "segments", "matches")

_METRIC_LABELS: dict[str, str] = {
    "failure_rate": "失败率 (failure_rate)",
    "success_rate": "成功率 (success_rate)",
    "p95_latency_s": "P95 延迟 (p95_latency_s)",
    "avg_tapies_per_task": "单任务成本 (avg_tapies_per_task)",
    "total_tapies": "总 Tapies 消耗 (total_tapies)",
    "task_volume": "任务量 (task_volume)",
    "active_users": "活跃用户数 (active_users)",
    "retry_rate": "重试率 (retry_rate)",
    "timeout_rate": "超时率 (timeout_rate)",
}

_DIM_LABELS: dict[str, str] = {
    "model": "模型 (model)",
    "task_type": "任务类型 (task_type)",
    "resolution": "分辨率 (resolution)",
    "trigger_source": "触发来源 (trigger_source)",
    "canvas_mode": "画布模式 (canvas_mode)",
    "error_code": "错误码 (error_code)",
    "status": "状态 (status)",
    "plan": "套餐 (plan)",
    "acquisition_channel": "获客渠道 (acquisition_channel)",
}


def _is_ratio_metric(data: dict[str, Any]) -> bool:
    vt = str(data.get("value_type") or "")
    metric = str(data.get("metric") or "")
    return vt == "ratio" or metric.endswith("_rate")


def _fmt_val(val: float | None, is_ratio: bool, signed: bool = False) -> str:
    if val is None:
        return "N/A"
    sign = "+" if signed else ""
    if is_ratio:
        return f"{val * 100:{sign}.2f}%"
    if abs(val) >= 100:
        return f"{val:{sign},.1f}"
    return f"{val:{sign}.2f}"


def _fmt_pp(val: float | None, is_ratio: bool, signed: bool = True) -> str:
    if val is None:
        return "N/A"
    sign = "+" if signed else ""
    if is_ratio:
        return f"{val * 100:{sign}.2f}pp"
    if abs(val) >= 100:
        return f"{val:{sign},.1f}"
    return f"{val:{sign}.2f}"


def _short_date(d: Any) -> str:
    txt = str(d or "")
    return txt[5:] if len(txt) == 10 and txt[4] == "-" and txt[7] == "-" else txt


def summarize_report_charts(record: dict[str, Any]) -> list[tuple[str, str]]:
    """Return [(filename, concise_summary)] for charts producible from a trace record."""
    items: list[tuple[str, str]] = []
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
        token = _file_token(step_id)
        metric = str(data.get("metric") or step_id)
        m_label = _METRIC_LABELS.get(metric, metric)
        is_ratio = _is_ratio_metric(data)
        if name == "metric_timeseries":
            rng = data.get("range") or []
            win = f"{rng[0]}~{rng[1]}" if len(rng) == 2 else ""
            base = data.get("baseline") or {}
            med = _fmt_val(base.get("median"), is_ratio)
            anoms = data.get("anomalous_dates") or []
            items.append(
                (
                    f"timeseries_{token}.png",
                    f"{m_label} 日度时序（{win} · 基线中位 {med} · 异常日 {len(anoms)} 天）",
                )
            )
        elif name == "compare_segments":
            dim = str(data.get("dimension") or "")
            tot = data.get("total") or {}
            chg = _fmt_pp(tot.get("change"), is_ratio)
            segs = data.get("segments") or []
            top_part = ""
            if segs and isinstance(segs[0], dict):
                top_val = segs[0].get("value")
                top_c = _fmt_pp(segs[0].get("contribution"), is_ratio)
                top_part = f" · 主导 {top_val} ({top_c})"
            mode = "Kitagawa 分解" if data.get("decomposition") == "kitagawa" else "维度拆解"
            items.append(
                (
                    f"segments_{token}.png",
                    f"{m_label} × {dim} {mode}（Δ={chg}{top_part}）",
                )
            )
    return items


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


def _style_axes(ax: Any, *, grid_axis: str = "y") -> None:
    ax.set_facecolor("#F8FAFC")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#CBD5E1")
    ax.spines["bottom"].set_color("#CBD5E1")
    ax.tick_params(colors="#334155", labelsize=9)
    ax.grid(axis=grid_axis, linestyle="--", linewidth=0.7, color="#E2E8F0", alpha=0.9)
    ax.set_axisbelow(True)


def _plot_timeseries(plt: Any, data: dict[str, Any], path: Path, step_id: str) -> None:
    from matplotlib.ticker import FuncFormatter

    series = timeseries_series(data)
    is_ratio = _is_ratio_metric(data)
    metric = str(data.get("metric") or step_id)
    m_label = _METRIC_LABELS.get(metric, metric)
    dates = [str(d) for d in series["dates"]]
    vals = [_gap(v) for v in series["values"]]

    years = {d[:4] for d in dates if len(d) >= 4}
    x_labels = [_short_date(d) for d in dates] if len(years) <= 1 else dates
    xs = list(range(len(dates)))

    fig, ax = plt.subplots(figsize=(9.8, 4.9))
    fig.patch.set_facecolor("white")
    try:
        _style_axes(ax, grid_axis="y")
        low, high = series["baseline_low"], series["baseline_high"]
        if low is not None and high is not None and low != high:
            ax.axhspan(
                low, high, color="#DBEAFE", alpha=0.60, zorder=1, label="稳健基线带 (Median ± MAD)"
            )
        if series["baseline_median"] is not None:
            med_txt = _fmt_val(series["baseline_median"], is_ratio)
            ax.axhline(
                series["baseline_median"],
                color="#2563EB",
                linestyle="--",
                linewidth=1.35,
                alpha=0.85,
                zorder=2,
                label=f"基线中位数 ({med_txt})",
            )
        ax.plot(
            xs,
            vals,
            color="#1D4ED8",
            linewidth=2.3,
            marker="o",
            markersize=6.5,
            markerfacecolor="white",
            markeredgewidth=2.0,
            zorder=3,
            label="日度指标值",
        )
        anom_set = set(series["anomalous_dates"])
        anom_pts = [
            (i, v)
            for i, (d, v) in enumerate(zip(dates, vals))
            if d in anom_set and v == v
        ]
        if anom_pts:
            ax.scatter(
                [i for i, _ in anom_pts],
                [v for _, v in anom_pts],
                color="#DC2626",
                s=72,
                zorder=5,
                label="异常日 (|z|≥3)",
            )

        # Compute clean Y limits with generous headroom for point annotations
        y_pool = [v for v in vals if v == v]
        for bound in (low, high, series["baseline_median"]):
            if bound is not None:
                y_pool.append(float(bound))
        if y_pool:
            ymin, ymax = min(y_pool), max(y_pool)
            span = max(ymax - ymin, abs(ymax) * 0.08, 1e-4)
            ax.set_ylim(ymin - span * 0.16, ymax + span * 0.24)

        # Annotate points cleanly without overlapping legend (legend sits above axes)
        if len(xs) <= 7:
            for i, v in zip(xs, vals):
                if v != v:
                    continue
                is_anom = dates[i] in anom_set
                ax.annotate(
                    _fmt_val(v, is_ratio),
                    xy=(i, v),
                    xytext=(0, 9),
                    textcoords="offset points",
                    ha="center",
                    va="bottom",
                    fontsize=8.8,
                    fontweight="bold",
                    color="#DC2626" if is_anom else "#1E3A8A",
                )
        elif anom_pts:
            for i, v in anom_pts[:6]:
                ax.annotate(
                    _fmt_val(v, is_ratio),
                    xy=(i, v),
                    xytext=(0, 8),
                    textcoords="offset points",
                    ha="center",
                    va="bottom",
                    fontsize=8.2,
                    fontweight="bold",
                    color="#DC2626",
                )

        ax.set_xticks(xs, x_labels)
        if len(xs) > 8:
            plt.setp(ax.get_xticklabels(), rotation=30, ha="right")
        if is_ratio:
            ax.yaxis.set_major_formatter(FuncFormatter(lambda y, _p: f"{y * 100:.1f}%"))
            ax.set_ylabel("指标值 (%)", fontsize=9.5, color="#334155")
        else:
            ax.set_ylabel("指标值", fontsize=9.5, color="#334155")
        ax.set_xlabel("日期 (MM-DD)" if len(years) <= 1 else "日期", fontsize=9.5, color="#334155")

        # Subtitle with window, baseline stats, anomalies & max |z|
        rng = data.get("range") or ([dates[0], dates[-1]] if dates else ["", ""])
        med_s = _fmt_val(series["baseline_median"], is_ratio)
        mad_s = _fmt_val(series["baseline_mad"], is_ratio)
        zs = [
            float(d["z"])
            for d in (data.get("days") or [])
            if isinstance(d, dict) and d.get("z") is not None
        ]
        z_part = ""
        if zs:
            peak_z = max(zs, key=abs)
            z_part = f" · 峰值稳健 z={peak_z:+.2f}"
        flt = data.get("filters") or {}
        flt_part = (
            " · " + ", ".join(f"{k}={v}" for k, v in flt.items())
            if isinstance(flt, dict) and flt
            else ""
        )

        fig.text(
            0.075,
            0.945,
            f"{m_label} · 日度时序监测 [{step_id}]",
            fontsize=13,
            fontweight="bold",
            color="#0F172A",
        )
        fig.text(
            0.075,
            0.892,
            f"窗口 {rng[0]} ~ {rng[1]}{flt_part} · 基线中位 {med_s} · MAD {mad_s}"
            f" · 异常日 {len(anom_pts)} 天{z_part}",
            fontsize=9.2,
            color="#475569",
        )
        ax.legend(
            loc="lower left",
            bbox_to_anchor=(0.0, 1.01),
            ncol=4,
            frameon=False,
            fontsize=8.8,
            handlelength=2.0,
            columnspacing=1.4,
        )
        fig.subplots_adjust(left=0.095, right=0.97, top=0.80, bottom=0.14)
        fig.savefig(path, dpi=150)
    finally:
        plt.close(fig)


def _plot_segments(plt: Any, data: dict[str, Any], path: Path, step_id: str) -> None:
    from matplotlib.ticker import FuncFormatter

    bars = contribution_bars(data)
    is_ratio = _is_ratio_metric(data)
    metric = str(data.get("metric") or step_id)
    m_label = _METRIC_LABELS.get(metric, metric)
    dim = str(data.get("dimension") or "")
    dim_label = _DIM_LABELS.get(dim, dim)

    fig_h = max(4.3, 0.54 * max(len(bars), 1) + 1.45)
    fig, ax = plt.subplots(figsize=(9.8, fig_h))
    fig.patch.set_facecolor("white")
    try:
        _style_axes(ax, grid_axis="x")
        labels = [str(bar["segment"]) for bar in bars]
        has_effect = any(
            bar["rate_effect"] is not None or bar["structure_effect"] is not None for bar in bars
        )
        all_vals: list[float] = [0.0]
        if has_effect:
            _paired_effects(ax, bars)
            for b in bars:
                for key in ("rate_effect", "structure_effect"):
                    if b[key] is not None:
                        all_vals.append(float(b[key]))
        else:
            ys, vals = _present(bars, "contribution")
            if ys:
                ax.barh(ys, vals, height=0.52, color="#2563EB", label="贡献")
                all_vals.extend(float(v) for v in vals)

        if labels:
            ax.set_yticks(list(range(len(labels))), labels)
            ax.invert_yaxis()
        ax.axvline(0, color="#0F172A", linewidth=0.9, zorder=3)

        # Generous X margins + direct value labels on prominent bars
        xmin, xmax = min(all_vals), max(all_vals)
        xspan = max(xmax - xmin, 1e-4)
        ax.set_xlim(xmin - xspan * 0.18, xmax + xspan * 0.18)
        max_abs = max((abs(v) for v in all_vals), default=0.0)
        threshold = max_abs * 0.045
        if has_effect:
            for idx, bar in enumerate(bars):
                for key, offset in (("rate_effect", -0.19), ("structure_effect", 0.19)):
                    val = bar[key]
                    if val is None or abs(float(val)) < threshold:
                        continue
                    v = float(val)
                    ax.annotate(
                        _fmt_pp(v, is_ratio),
                        xy=(v, idx + offset),
                        xytext=(5 if v >= 0 else -5, 0),
                        textcoords="offset points",
                        ha="left" if v >= 0 else "right",
                        va="center",
                        fontsize=8.2,
                        color="#1E293B",
                    )
        else:
            for idx, bar in enumerate(bars):
                val = bar["contribution"]
                if val is None or abs(float(val)) < threshold:
                    continue
                v = float(val)
                ax.annotate(
                    _fmt_pp(v, is_ratio),
                    xy=(v, idx),
                    xytext=(5 if v >= 0 else -5, 0),
                    textcoords="offset points",
                    ha="left" if v >= 0 else "right",
                    va="center",
                    fontsize=8.2,
                    color="#1E293B",
                )

        if is_ratio:
            ax.xaxis.set_major_formatter(
                FuncFormatter(lambda x, _p: f"{x * 100:+.1f}pp" if x != 0 else "0pp")
            )
            ax.set_xlabel("对总变化的贡献（百分点 pp）", fontsize=9.5, color="#334155")
        else:
            ax.set_xlabel("贡献", fontsize=9.5, color="#334155")

        mode_title = (
            "Kitagawa 率/结构分解" if data.get("decomposition") == "kitagawa" else "维度拆解"
        )
        flt = data.get("filters") or {}
        flt_part = (
            " · " + ", ".join(f"{k}={v}" for k, v in flt.items())
            if isinstance(flt, dict) and flt
            else ""
        )
        t_win = data.get("target") or {}
        b_win = data.get("baseline") or {}
        tot = data.get("total") or {}
        sub_parts: list[str] = []
        if t_win.get("start") and t_win.get("end"):
            sub_parts.append(f"目标 {_short_date(t_win['start'])}~{_short_date(t_win['end'])}")
        if b_win.get("start") and b_win.get("end"):
            sub_parts[-1] = (
                f"{sub_parts[-1]} vs 基线 {_short_date(b_win['start'])}~{_short_date(b_win['end'])}"
            )
        if tot.get("change") is not None:
            chg_s = _fmt_pp(tot.get("change"), is_ratio)
            if tot.get("rate_effect") is not None and tot.get("structure_effect") is not None:
                r_s = _fmt_pp(tot.get("rate_effect"), is_ratio)
                s_s = _fmt_pp(tot.get("structure_effect"), is_ratio)
                sub_parts.append(f"总变化 Δ={chg_s} = 率效应 {r_s} + 结构效应 {s_s}")
            else:
                sub_parts.append(f"总变化 Δ={chg_s}")

        fig.text(
            0.16,
            0.945,
            f"{m_label} · {mode_title}（{dim_label}{flt_part}）[{step_id}]",
            fontsize=12.5,
            fontweight="bold",
            color="#0F172A",
        )
        if sub_parts:
            fig.text(
                0.16,
                0.892,
                " · ".join(sub_parts),
                fontsize=9.2,
                color="#475569",
            )
        ax.legend(
            loc="lower left",
            bbox_to_anchor=(0.0, 1.01),
            ncol=2,
            frameon=False,
            fontsize=8.8,
            columnspacing=1.6,
        )
        fig.subplots_adjust(left=0.16, right=0.97, top=0.80, bottom=0.13)
        fig.savefig(path, dpi=150)
    finally:
        plt.close(fig)


def _paired_effects(ax: Any, bars: list[dict[str, Any]]) -> None:
    rate_y, rate_v = _present(bars, "rate_effect", offset=-0.19)
    struct_y, struct_v = _present(bars, "structure_effect", offset=0.19)
    if rate_y:
        ax.barh(rate_y, rate_v, height=0.36, color="#2563EB", label="率效应（组内指标变化）")
    if struct_y:
        ax.barh(struct_y, struct_v, height=0.36, color="#F59E0B", label="结构效应（流量占比变化）")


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
