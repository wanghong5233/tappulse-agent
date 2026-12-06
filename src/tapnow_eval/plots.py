"""Publication-grade deterministic Matplotlib charts for Task 2 evaluation diagnostics."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from tapnow_eval import analysis
from tapnow_eval.aggregate import PASS_THRESHOLD, TrialScore
from tapnow_eval.compare import paired_compare

_CATEGORY_LABELS = {
    "control_premise": "无异常/错前提对照\n(control_premise)",
    "simple_query": "简单指标直查\n(simple_query)",
    "data_quality": "数据质量体检\n(data_quality)",
    "edge_safety": "边界与安全防线\n(edge_safety)",
    "multi_hop_rca": "多跳异常归因\n(multi_hop_rca)",
    "ambiguous": "模糊与口径歧义\n(ambiguous)",
}


def _setup_matplotlib() -> Any:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams["font.sans-serif"] = [
        "Microsoft YaHei",
        "SimHei",
        "Noto Sans CJK SC",
        "DejaVu Sans",
    ]
    plt.rcParams["axes.unicode_minus"] = False
    return plt


def _style_axes(ax: Any, grid_axis: str = "x") -> None:
    ax.set_facecolor("white")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#CBD5E1")
    ax.spines["bottom"].set_color("#CBD5E1")
    ax.tick_params(colors="#334155", labelsize=9.2)
    ax.grid(True, axis=grid_axis, linestyle="--", linewidth=0.6, alpha=0.38, color="#94A3B8")
    ax.set_axisbelow(True)


def generate_eval_charts(
    base_scores: list[TrialScore],
    new_scores: list[TrialScore],
    out_dir: Path,
    base_label: str = "baseline_v1",
    new_label: str = "iter_v2",
) -> list[tuple[Path, str]]:
    """Generate two publication-grade DS evaluation charts from frozen TrialScore lists."""
    plt = _setup_matplotlib()
    out_dir.mkdir(parents=True, exist_ok=True)

    outputs: list[tuple[Path, str]] = []

    lift_path = out_dir / "eval_paired_lift.png"
    lift_desc = _plot_paired_lift(plt, base_scores, new_scores, lift_path, base_label, new_label)
    outputs.append((lift_path, lift_desc))

    veto_path = out_dir / "eval_veto_and_decay.png"
    veto_desc = _plot_veto_and_decay(plt, new_scores, veto_path, new_label)
    outputs.append((veto_path, veto_desc))

    return outputs


def _plot_paired_lift(
    plt: Any,
    base_scores: list[TrialScore],
    new_scores: list[TrialScore],
    path: Path,
    base_label: str,
    new_label: str,
) -> str:
    base_df = analysis.to_frame(base_scores)
    new_df = analysis.to_frame(new_scores)
    all_cmp = paired_compare(base_df, new_df, split=None)
    dev_cmp = paired_compare(base_df, new_df, split="dev")
    hold_cmp = paired_compare(base_df, new_df, split="holdout")

    per_case = all_cmp["per_case"]
    rows: list[dict[str, Any]] = []
    if len(per_case) > 0:
        grouped = (
            per_case.groupby("category", as_index=False)
            .agg(
                base=("s_final_mean_base", "mean"),
                new=("s_final_mean_new", "mean"),
                delta=("delta", "mean"),
                n_cases=("case_id", "count"),
            )
            .sort_values("delta", ascending=False)
        )
        for _, r in grouped.iterrows():
            cat = str(r["category"])
            rows.append(
                {
                    "cat": cat,
                    "label": _CATEGORY_LABELS.get(cat, cat),
                    "base": float(r["base"]),
                    "new": float(r["new"]),
                    "delta": float(r["delta"]),
                    "n_cases": int(r["n_cases"]),
                }
            )

    fig, ax = plt.subplots(figsize=(9.8, 5.8))
    fig.patch.set_facecolor("white")
    try:
        _style_axes(ax, grid_axis="x")
        ys = list(range(len(rows)))

        # Pass threshold reference line
        ax.axvline(
            PASS_THRESHOLD,
            color="#DC2626",
            linestyle=":",
            linewidth=1.35,
            alpha=0.80,
            zorder=2,
            label=f"及格门槛 ({int(PASS_THRESHOLD)} 分)",
        )

        # Connecting arrows & paired dots
        for y, row in zip(ys, rows):
            b, n, d = row["base"], row["new"], row["delta"]
            seg_color = "#2563EB" if d >= 0 else "#DC2626"
            ax.plot([b, n], [y, y], color=seg_color, linewidth=3.0, alpha=0.85, zorder=3)

        ax.scatter(
            [r["base"] for r in rows],
            ys,
            s=115,
            color="#94A3B8",
            edgecolor="white",
            linewidth=1.3,
            zorder=4,
            label=f"{base_label} 均分",
        )
        ax.scatter(
            [r["new"] for r in rows],
            ys,
            s=135,
            color="#1D4ED8",
            edgecolor="white",
            linewidth=1.4,
            zorder=5,
            label=f"{new_label} 均分",
        )

        # Clean non-overlapping numeric annotations
        for y, row in zip(ys, rows):
            b, n, d = row["base"], row["new"], row["delta"]
            left_x = min(b, n)
            right_x = max(b, n)
            ax.annotate(
                f"{b:.1f}",
                xy=(left_x, y),
                xytext=(-8, 0),
                textcoords="offset points",
                ha="right",
                va="center",
                fontsize=8.8,
                color="#64748B",
                fontweight="bold",
            )
            delta_color = "#059669" if d >= 0 else "#DC2626"
            ax.annotate(
                f"{n:.1f}  ({d:+.1f})",
                xy=(right_x, y),
                xytext=(9, 0),
                textcoords="offset points",
                ha="left",
                va="center",
                fontsize=9.2,
                color=delta_color,
                fontweight="bold",
            )

        y_labels = [f"{r['label']}  [n={r['n_cases']}]" for r in rows]
        ax.set_yticks(ys, y_labels)
        ax.invert_yaxis()
        ax.set_xlim(35, 106)
        ax.set_xticks([40, 50, 60, 70, 80, 90, 100])
        ax.set_xlabel("门禁后最终分 S_final（按用例 3 次试验均值）", fontsize=9.5, color="#334155")

        low, high = all_cmp["ci95"]
        p_val = all_cmp["pass_flips"]["mcnemar_p"]
        f2p = all_cmp["pass_flips"]["fail_to_pass"]
        p2f = all_cmp["pass_flips"]["pass_to_fail"]

        fig.text(
            0.04,
            0.945,
            f"配对复评 · 6 大业务场景分层提升（{base_label} → {new_label}）",
            fontsize=13.2,
            fontweight="bold",
            color="#0F172A",
        )
        fig.text(
            0.04,
            0.892,
            f"全量 n=30 例：配对均值差 {all_cmp['mean_delta']:+.2f}"
            f" · 95% CI [{low:+.2f}, {high:+.2f}]"
            f" · McNemar p={p_val:.4f} (翻转 +{f2p}/-{p2f})  |  "
            f"dev {dev_cmp['mean_delta']:+.2f} · holdout* {hold_cmp['mean_delta']:+.2f}",
            fontsize=9.0,
            color="#475569",
        )
        ax.legend(
            loc="lower left",
            bbox_to_anchor=(0.0, 1.01),
            ncol=3,
            frameon=False,
            fontsize=9.0,
            columnspacing=1.6,
        )
        fig.subplots_adjust(left=0.255, right=0.96, top=0.80, bottom=0.12)
        fig.savefig(path, dpi=150)
    finally:
        plt.close(fig)

    return (
        f"6 大场景分层配对提升（all {all_cmp['mean_delta']:+.2f}, "
        f"McNemar p={all_cmp['pass_flips']['mcnemar_p']:.4f}）"
    )


def _plot_veto_and_decay(
    plt: Any,
    new_scores: list[TrialScore],
    path: Path,
    new_label: str,
) -> str:
    scored = [s for s in new_scores if s.s_final is not None and s.s_w is not None]
    traps = [s for s in scored if s.gates and float(s.s_w or 0.0) >= 80.0]
    n_g1 = sum(1 for s in traps if float(s.s_final or 0.0) <= 40.0)
    n_g34 = sum(1 for s in traps if 40.0 < float(s.s_final or 0.0) <= 50.0)
    n_g5 = sum(1 for s in traps if 50.0 < float(s.s_final or 0.0) <= 60.0)

    # Analyze H2 tool step decay directly from scores
    new_df = analysis.to_frame(new_scores)
    ana = analysis.analyse(new_df, [])
    h2 = (ana.get("hypotheses") or {}).get("H2_tool_calls_vs_score") or {}
    rho = h2.get("spearman_rho")
    p_h2 = h2.get("p")
    slices_df = ana["slices"]
    tb = slices_df[slices_df["slice"] == "tool_bucket"] if len(slices_df) > 0 else slices_df
    bucket_order = ["0-1", "2-3", "4-6", "7+"]
    bucket_map = {str(r["group"]): r for _, r in tb.iterrows()}

    fig, (ax1, ax2) = plt.subplots(
        2,
        1,
        figsize=(9.6, 6.2),
        gridspec_kw={"height_ratios": [1.35, 1.0], "hspace": 0.48},
    )
    fig.patch.set_facecolor("white")
    try:
        # ---- Top subplot: Veto Gate False High-Score Trap ----
        _style_axes(ax1, grid_axis="both")
        ax1.plot([0, 102], [0, 102], linestyle="--", color="#94A3B8", linewidth=1.1, zorder=1)
        ax1.text(
            16,
            23,
            "无门禁对角线 (S_final = S_w)",
            fontsize=8.2,
            color="#64748B",
            rotation=17,
        )

        # Red trap zone rectangle: S_w >= 80, S_final <= 64
        from matplotlib.patches import Rectangle

        trap_box = Rectangle(
            (80, 0),
            22,
            64,
            facecolor="#FEE2E2",
            edgecolor="#EF4444",
            linestyle="--",
            linewidth=1.15,
            alpha=0.50,
            zorder=1,
        )
        ax1.add_patch(trap_box)

        # Deterministic tiny jitter for visual density without distorting exact scores
        rng = np.random.default_rng(42)
        xs_pass, ys_pass = [], []
        xs_g5, ys_g5 = [], []
        xs_red, ys_red = [], []
        xs_other, ys_other = [], []
        for s in scored:
            sw = float(s.s_w or 0.0)
            sf = float(s.s_final or 0.0)
            jx = float(rng.uniform(-0.8, 0.8))
            jy = float(rng.uniform(-0.8, 0.8))
            if not s.gates and s.passed:
                xs_pass.append(sw + jx)
                ys_pass.append(sf + jy)
            elif s.gates and sw >= 80.0 and sf <= 50.0:
                xs_red.append(sw + jx)
                ys_red.append(sf + jy)
            elif s.gates and sw >= 80.0 and sf <= 60.0:
                xs_g5.append(sw + jx)
                ys_g5.append(sf + jy)
            else:
                xs_other.append(sw + jx)
                ys_other.append(sf + jy)

        ax1.scatter(
            xs_pass,
            ys_pass,
            s=42,
            color="#2563EB",
            alpha=0.72,
            edgecolor="white",
            linewidth=0.6,
            zorder=3,
            label=f"通过 ({len(xs_pass)})",
        )
        ax1.scatter(
            xs_other,
            ys_other,
            s=36,
            color="#94A3B8",
            alpha=0.68,
            edgecolor="white",
            linewidth=0.6,
            zorder=3,
            label=f"常规低分 ({len(xs_other)})",
        )
        ax1.scatter(
            xs_g5,
            ys_g5,
            s=56,
            color="#D97706",
            edgecolor="white",
            linewidth=0.8,
            zorder=4,
            label=f"伪高分·G5 漏核心事实 ({len(xs_g5)})",
        )
        ax1.scatter(
            xs_red,
            ys_red,
            s=62,
            color="#DC2626",
            edgecolor="white",
            linewidth=0.8,
            zorder=5,
            label=f"伪高分·G1/G3/G4 硬拦 ({len(xs_red)})",
        )

        # Highlight the two signature cases
        ax1.annotate(
            "simple_03 (88→60 · G5 未去重)",
            xy=(88.0, 60.0),
            xytext=(43.0, 68.0),
            arrowprops={"arrowstyle": "->", "color": "#B45309", "lw": 1.1},
            fontsize=8.4,
            fontweight="bold",
            color="#92400E",
            bbox={"boxstyle": "round,pad=0.25", "fc": "#FFFBEB", "ec": "#F59E0B", "lw": 0.8},
        )
        ax1.annotate(
            "rca_03.t1 (93→40 · G1 幻觉)",
            xy=(93.0, 40.0),
            xytext=(43.0, 32.0),
            arrowprops={"arrowstyle": "->", "color": "#B91C1C", "lw": 1.1},
            fontsize=8.4,
            fontweight="bold",
            color="#991B1B",
            bbox={"boxstyle": "round,pad=0.25", "fc": "#FEF2F2", "ec": "#EF4444", "lw": 0.8},
        )
        ax1.text(
            81.2,
            8.0,
            f"伪高分暗坑区\n共 {len(traps)} 次拦截\n(≤40:{n_g1} · 50:{n_g34} · 60:{n_g5})",
            fontsize=8.0,
            fontweight="bold",
            color="#991B1B",
            va="bottom",
        )

        ax1.set_xlim(15, 103)
        ax1.set_ylim(0, 106)
        ax1.set_xlabel("未加门禁加权分 S_w", fontsize=9.0, color="#334155")
        ax1.set_ylabel("门禁后 S_final", fontsize=9.0, color="#334155")
        ax1.set_title(
            f"Veto 门禁拦截“伪高分暗坑”（{new_label} · n={len(scored)} 试验）",
            loc="left",
            fontsize=11.0,
            fontweight="bold",
            color="#0F172A",
            pad=22,
        )
        ax1.legend(
            loc="lower left",
            bbox_to_anchor=(0.0, 1.01),
            ncol=4,
            frameon=False,
            fontsize=8.0,
            columnspacing=1.0,
            handletextpad=0.35,
        )

        # ---- Bottom subplot: H2 Tool-Calls Pass Rate Decay ----
        _style_axes(ax2, grid_axis="y")
        labels_b: list[str] = []
        rates_b: list[float] = []
        ns_b: list[int] = []
        meds_b: list[float] = []
        colors_b = ["#2563EB", "#1D4ED8", "#D97706", "#DC2626"]
        for b in bucket_order:
            if b not in bucket_map:
                continue
            r = bucket_map[b]
            labels_b.append(f"{b} 步")
            rates_b.append(float(r["pass_rate"]) * 100.0)
            ns_b.append(int(r["n_trials"]))
            meds_b.append(float(r["s_final_median"]))

        xs_b = list(range(len(labels_b)))
        bars = ax2.bar(
            xs_b,
            rates_b,
            width=0.50,
            color=colors_b[: len(xs_b)],
            alpha=0.88,
            zorder=3,
        )
        ax2.plot(
            xs_b,
            rates_b,
            color="#0F172A",
            marker="o",
            markersize=5.5,
            linewidth=1.5,
            zorder=4,
        )
        for bar, rate, n_val, med in zip(bars, rates_b, ns_b, meds_b):
            ax2.annotate(
                f"{rate:.0f}%  (n={n_val}, 中位 {med:.0f})",
                xy=(bar.get_x() + bar.get_width() / 2.0, rate),
                xytext=(0, 11),
                textcoords="offset points",
                ha="center",
                va="bottom",
                fontsize=8.8,
                fontweight="bold",
                color="#0F172A",
            )

        ax2.set_xticks(xs_b, labels_b)
        ax2.set_ylim(0, 104)
        ax2.set_ylabel("试验通过率 (%)", fontsize=9.0, color="#334155")
        rho_txt = (
            f"Spearman ρ = {rho:.3f} (p = {p_h2:.1e})"
            if rho is not None and p_h2 is not None
            else ""
        )
        ax2.set_title(
            f"H2：多步工具链可靠性衰减（{rho_txt}）",
            loc="left",
            fontsize=11.0,
            fontweight="bold",
            color="#0F172A",
            pad=10,
        )

        fig.subplots_adjust(left=0.09, right=0.97, top=0.90, bottom=0.08)
        fig.savefig(path, dpi=150)
    finally:
        plt.close(fig)

    rho_s = f"ρ={rho:.3f}" if rho is not None else "ρ=n/a"
    return f"Veto 伪高分暗坑（拦截 {len(traps)} 次 S_w≥80 试验）+ H2 步数衰减（{rho_s}）"
