"""Deterministic visual overview of tappulse.db -> data/figures/*.png."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import matplotlib

matplotlib.use("Agg", force=True)
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "data" / "tappulse.db"
DEFAULT_OUT = ROOT / "data" / "figures"

PALETTE = {
    "free": "#4E79A7",
    "basic": "#59A14F",
    "pro": "#F28E2B",
    "ultimate": "#E15759",
    "overall": "#1F2937",
    "alert": "#D9381E",
    "secondary": "#76B7B2",
    "muted": "#9CA3AF",
}


def _setup_style() -> None:
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["axes.spines.top"] = False
    plt.rcParams["axes.spines.right"] = False
    plt.rcParams["figure.facecolor"] = "white"
    plt.rcParams["axes.facecolor"] = "white"


def plot_01_volume_and_distributions(conn: sqlite3.Connection, out_dir: Path) -> Path:
    df = pd.read_sql_query(
        """
        WITH dedup AS (SELECT MIN(rowid) AS rid FROM generation_tasks GROUP BY task_id)
        SELECT t.created_date, u.plan, COUNT(*) AS tasks
        FROM generation_tasks t JOIN users u ON u.user_id = t.user_id
        WHERE t.rowid IN (SELECT rid FROM dedup)
        GROUP BY t.created_date, u.plan ORDER BY t.created_date
        """,
        conn,
    )
    piv = df.pivot(index="created_date", columns="plan", values="tasks").fillna(0)
    piv = piv[["free", "basic", "pro", "ultimate"]]
    dates = pd.to_datetime(piv.index)

    hrs = pd.read_sql_query(
        """
        WITH dedup AS (SELECT MIN(rowid) AS rid FROM generation_tasks GROUP BY task_id)
        SELECT CAST(SUBSTR(created_at, 12, 2) AS INTEGER) AS hr, COUNT(*) AS n
        FROM generation_tasks WHERE rowid IN (SELECT rid FROM dedup)
        GROUP BY hr ORDER BY hr
        """,
        conn,
    )
    u_counts = [
        r[0]
        for r in conn.execute(
            """
            WITH dedup AS (SELECT MIN(rowid) AS rid FROM generation_tasks GROUP BY task_id)
            SELECT COUNT(*) FROM generation_tasks WHERE rowid IN (SELECT rid FROM dedup)
            GROUP BY user_id ORDER BY 1 DESC
            """
        ).fetchall()
    ]
    n_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    padded = np.array(u_counts + [0] * (n_users - len(u_counts)), dtype=float)
    cum_users = np.arange(1, n_users + 1) / n_users * 100.0
    cum_tasks = np.cumsum(padded) / padded.sum() * 100.0
    top10_share = float(cum_tasks[n_users // 10 - 1])

    fig = plt.figure(figsize=(12.2, 6.8))
    gs = fig.add_gridspec(2, 2, height_ratios=[1.25, 1.0], hspace=0.38, wspace=0.22)
    ax_top = fig.add_subplot(gs[0, :])
    ax_hr = fig.add_subplot(gs[1, 0])
    ax_lz = fig.add_subplot(gs[1, 1])

    bottom = np.zeros(len(piv))
    labels = {
        "free": "free 套餐",
        "basic": "basic 套餐",
        "pro": "pro 套餐",
        "ultimate": "ultimate 套餐",
    }
    for plan in ["free", "basic", "pro", "ultimate"]:
        vals = piv[plan].to_numpy()
        ax_top.bar(
            dates, vals, bottom=bottom, width=0.78, color=PALETTE[plan], label=labels[plan], alpha=0.9
        )
        bottom += vals

    ax_top.axvspan(
        pd.Timestamp("2026-11-08") - pd.Timedelta(hours=12),
        pd.Timestamp("2026-11-14") + pd.Timedelta(hours=12),
        color="#FDE68A",
        alpha=0.38,
        zorder=0,
        label="E2: 11.11 拉新期 (free 流量 ×2.2)",
    )
    l1_x = pd.Timestamp("2026-11-30")
    l1_y = float(bottom[-1])
    ax_top.annotate(
        f"L1: 11-30 分区 partial\n仅入库 {int(l1_y)} 条 (~60%)",
        xy=(l1_x, l1_y),
        xytext=(pd.Timestamp("2026-11-19"), max(bottom) * 0.84),
        arrowprops=dict(arrowstyle="->", color=PALETTE["alert"], lw=1.5),
        fontsize=9,
        fontweight="bold",
        color=PALETTE["alert"],
        bbox=dict(boxstyle="round,pad=0.3", fc="#FEF2F2", ec=PALETTE["alert"], lw=1.0),
    )
    total_dedup = int(piv.to_numpy().sum())
    ax_top.set_title(
        f"图 1A｜全周期日去重任务量与套餐构成（2026-10-01 至 11-30，61 天共 {total_dedup:,} 条去重任务）",
        fontsize=11.5,
        fontweight="bold",
    )
    ax_top.set_ylabel("去重任务数 / 天")
    ax_top.xaxis.set_major_locator(mdates.DayLocator(interval=5))
    ax_top.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))
    ax_top.grid(axis="y", linestyle="--", alpha=0.3)
    ax_top.legend(ncol=5, loc="upper left", frameon=False, fontsize=8.8)

    hr_share = hrs["n"] / hrs["n"].sum() * 100.0
    hr_colors = [PALETTE["alert"] if h >= 20 else PALETTE["free"] for h in hrs["hr"]]
    ax_hr.bar(hrs["hr"], hr_share, color=hr_colors, width=0.75, alpha=0.88)
    ax_hr.set_xticks(range(0, 24, 2), [f"{h:02d}h" for h in range(0, 24, 2)])
    ax_hr.set_ylabel("占全天任务比例 (%)")
    ax_hr.set_title("图 1B｜24 小时日内分布（20:00–23:59 晚高峰占 38.0%）", fontsize=10.5, fontweight="bold")
    ax_hr.grid(axis="y", linestyle="--", alpha=0.3)

    ax_lz.plot(cum_users, cum_tasks, lw=2.2, color=PALETTE["free"], label="用户任务集中度曲线")
    ax_lz.plot([0, 100], [0, 100], linestyle="--", lw=1.1, color=PALETTE["muted"], label="均匀分布对角线")
    ax_lz.scatter([10.0], [top10_share], color=PALETTE["alert"], zorder=4)
    ax_lz.annotate(
        f"Top 10% 活跃用户\n贡献 {top10_share:.1f}% 任务",
        xy=(10.0, top10_share),
        xytext=(26.0, top10_share - 14.0),
        arrowprops=dict(arrowstyle="->", color=PALETTE["alert"], lw=1.3),
        fontsize=9,
        fontweight="bold",
        color=PALETTE["alert"],
    )
    ax_lz.set_xlim(0, 100)
    ax_lz.set_ylim(0, 102)
    ax_lz.set_xlabel("累计用户占比 (%)")
    ax_lz.set_ylabel("累计任务量占比 (%)")
    ax_lz.set_title("图 1C｜用户活跃度重尾分布（9,000 名注册用户）", fontsize=10.5, fontweight="bold")
    ax_lz.grid(linestyle="--", alpha=0.3)
    ax_lz.legend(loc="lower right", frameon=False, fontsize=8.5)

    out = out_dir / "01_daily_volume_and_l1.png"
    fig.savefig(out, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return out


def plot_02_e1_e3_anomalies(conn: sqlite3.Connection, out_dir: Path) -> Path:
    e1 = pd.read_sql_query(
        """
        WITH dedup AS (
          SELECT MIN(rowid) AS rid FROM generation_tasks
          WHERE created_date >= '2026-11-01' GROUP BY task_id
        )
        SELECT created_date,
          SUM(CASE WHEN model='seedance-2.5' AND resolution='1080p' AND task_type='image_to_video' AND error_code='TIMEOUT' THEN 1 ELSE 0 END) * 100.0 /
            NULLIF(SUM(CASE WHEN model='seedance-2.5' AND resolution='1080p' AND task_type='image_to_video' AND status IN ('succeeded','failed') THEN 1 ELSE 0 END), 0) AS seedance_timeout_pct,
          SUM(CASE WHEN model='nano-banana-2.1' AND error_code='SAFETY.OUTPUT' THEN 1 ELSE 0 END) * 100.0 /
            NULLIF(SUM(CASE WHEN model='nano-banana-2.1' AND status IN ('succeeded','failed') THEN 1 ELSE 0 END), 0) AS n1_safety_pct,
          SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) * 100.0 /
            NULLIF(SUM(CASE WHEN status IN ('succeeded','failed') THEN 1 ELSE 0 END), 0) AS overall_fail_pct
        FROM generation_tasks WHERE rowid IN (SELECT rid FROM dedup)
        GROUP BY created_date ORDER BY created_date
        """,
        conn,
    )
    e3 = pd.read_sql_query(
        """
        WITH dedup AS (
          SELECT MIN(rowid) AS rid FROM generation_tasks
          WHERE created_date >= '2026-11-01' GROUP BY task_id
        )
        SELECT created_date,
          SUM(CASE WHEN model='kling-o3' AND task_type='text_to_video' AND error_code='THIRD_PARTY.UNAVAILABLE' THEN 1 ELSE 0 END) * 100.0 /
            NULLIF(SUM(CASE WHEN model='kling-o3' AND task_type='text_to_video' AND status IN ('succeeded','failed') THEN 1 ELSE 0 END), 0) AS kling_unavail_pct,
          SUM(CASE WHEN model='kling-o3' AND status='failed' THEN 1 ELSE 0 END) * 100.0 /
            NULLIF(SUM(CASE WHEN model='kling-o3' AND status IN ('succeeded','failed') THEN 1 ELSE 0 END), 0) AS kling_all_fail_pct
        FROM generation_tasks WHERE rowid IN (SELECT rid FROM dedup)
        GROUP BY created_date ORDER BY created_date
        """,
        conn,
    )

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(11.8, 6.4), sharex=True)
    d1 = pd.to_datetime(e1["created_date"])
    ax1.plot(
        d1,
        e1["seedance_timeout_pct"],
        marker="o",
        markersize=4,
        lw=2.1,
        color=PALETTE["alert"],
        label="E1 根因切片: seedance-2.5 × 1080p × image_to_video TIMEOUT 率 (%)",
    )
    ax1.plot(
        d1,
        e1["n1_safety_pct"],
        marker="s",
        markersize=3.5,
        lw=1.5,
        linestyle="--",
        color=PALETTE["pro"],
        label="N1 同期次要噪音: nano-banana-2.1 SAFETY.OUTPUT 率 (%)",
    )
    ax1.plot(d1, e1["overall_fail_pct"], lw=1.4, color=PALETTE["overall"], alpha=0.75, label="全盘总失败率 (%)")
    ax1.axvspan(pd.Timestamp("2026-11-18"), pd.Timestamp("2026-11-20"), color="#FECACA", alpha=0.4)
    ax1.axvline(pd.Timestamp("2026-11-17"), color="#4B5563", linestyle=":", lw=1.3)
    ax1.axvline(pd.Timestamp("2026-11-21"), color="#059669", linestyle=":", lw=1.3)
    ax1.set_ylim(0, max(e1["seedance_timeout_pct"]) * 1.18)
    y_top = ax1.get_ylim()[1]
    ax1.text(pd.Timestamp("2026-11-17"), y_top * 0.84, " 11-17 灰度 30%", fontsize=8.5, color="#374151")
    ax1.text(pd.Timestamp("2026-11-21"), y_top * 0.84, " 11-21 回滚恢复", fontsize=8.5, color="#059669")
    ax1.set_title(
        "图 2A｜E1 发布回归（11-18~20 爆发）与 N1 同期次要噪音（change_log 有灰度/回滚记录）",
        fontsize=11,
        fontweight="bold",
    )
    ax1.set_ylabel("比率 (%)")
    ax1.grid(axis="y", linestyle="--", alpha=0.3)
    ax1.legend(loc="upper left", frameon=False, fontsize=8.8)

    d3 = pd.to_datetime(e3["created_date"])
    ax2.plot(
        d3,
        e3["kling_unavail_pct"],
        marker="o",
        markersize=4,
        lw=2.1,
        color="#7C3AED",
        label="E3 根因切片: kling-o3 × text_to_video THIRD_PARTY.UNAVAILABLE 率 (%)",
    )
    ax2.plot(
        d3,
        e3["kling_all_fail_pct"],
        lw=1.5,
        linestyle="--",
        color=PALETTE["secondary"],
        label="kling-o3 整体失败率 (%)",
    )
    ax2.axvspan(
        pd.Timestamp("2026-11-25"),
        pd.Timestamp("2026-11-27"),
        color="#DDD6FE",
        alpha=0.45,
        label="E3 供应商故障窗口 (change_log 无登记)",
    )
    ax2.axvline(pd.Timestamp("2026-11-05"), color=PALETTE["muted"], linestyle=":", lw=1.3)
    ax2.set_ylim(0, max(e3["kling_unavail_pct"]) * 1.18)
    ax2.text(
        pd.Timestamp("2026-11-05"),
        ax2.get_ylim()[1] * 0.55,
        " 11-05 N2 诱饵\n (flux-3 无影响配置变更)",
        fontsize=8.5,
        color="#4B5563",
    )
    ax2.set_title(
        "图 2B｜E3 上游供应商故障（11-25~27，需两层条件下钻）与 N2 变更日志诱饵（11-05）",
        fontsize=11,
        fontweight="bold",
    )
    ax2.set_ylabel("比率 (%)")
    ax2.xaxis.set_major_locator(mdates.DayLocator(interval=2))
    ax2.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))
    ax2.grid(axis="y", linestyle="--", alpha=0.3)
    ax2.legend(loc="upper left", frameon=False, fontsize=8.8)

    fig.tight_layout()
    out = out_dir / "02_e1_e3_anomalies.png"
    fig.savefig(out, dpi=150)
    plt.close(fig)
    return out


def plot_03_e2_simpson_and_g1(conn: sqlite3.Connection, out_dir: Path) -> Path:
    e2 = pd.read_sql_query(
        """
        WITH dedup AS (
          SELECT MIN(rowid) AS rid FROM generation_tasks
          WHERE created_date BETWEEN '2026-11-01' AND '2026-11-14' GROUP BY task_id
        )
        SELECT CASE WHEN t.created_date BETWEEN '2026-11-01' AND '2026-11-07' THEN '基线周 (11-01~07)'
                    ELSE '双11周 (11-08~14)' END AS period,
               u.plan,
               SUM(CASE WHEN t.status='failed' THEN 1 ELSE 0 END)*100.0 /
                 NULLIF(SUM(CASE WHEN t.status IN ('succeeded','failed') THEN 1 ELSE 0 END), 0) AS fail_pct
        FROM generation_tasks t JOIN users u ON u.user_id = t.user_id
        WHERE t.rowid IN (SELECT rid FROM dedup)
        GROUP BY period, u.plan
        """,
        conn,
    )
    overall = pd.read_sql_query(
        """
        WITH dedup AS (
          SELECT MIN(rowid) AS rid FROM generation_tasks
          WHERE created_date BETWEEN '2026-11-01' AND '2026-11-14' GROUP BY task_id
        )
        SELECT CASE WHEN created_date BETWEEN '2026-11-01' AND '2026-11-07' THEN '基线周 (11-01~07)'
                    ELSE '双11周 (11-08~14)' END AS period,
               SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END)*100.0 /
                 NULLIF(SUM(CASE WHEN status IN ('succeeded','failed') THEN 1 ELSE 0 END), 0) AS fail_pct
        FROM generation_tasks WHERE rowid IN (SELECT rid FROM dedup)
        GROUP BY period
        """,
        conn,
    )
    g1 = pd.read_sql_query(
        """
        WITH dedup AS (
          SELECT MIN(rowid) AS rid FROM generation_tasks
          WHERE created_date BETWEEN '2026-11-01' AND '2026-11-28' GROUP BY task_id
        )
        SELECT ((CAST(SUBSTR(t.created_date, 9, 2) AS INTEGER) - 1) / 7) + 1 AS nov_week,
               (julianday(t.started_at) - julianday(t.created_at)) * 86400.0 AS queue_s,
               CASE WHEN t.status='succeeded' AND t.completed_at > t.started_at
                    THEN (julianday(t.completed_at) - julianday(t.started_at)) * 86400.0 END AS run_s
        FROM generation_tasks t JOIN users u ON u.user_id = t.user_id
        WHERE t.rowid IN (SELECT rid FROM dedup)
          AND u.plan = 'free' AND t.started_at IS NOT NULL
        """,
        conn,
    )

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.0, 4.6))

    cats = ["大盘总计", "free", "basic", "pro", "ultimate"]
    ov_map = dict(zip(overall["period"], overall["fail_pct"]))
    b_vals = [ov_map["基线周 (11-01~07)"]]
    c_vals = [ov_map["双11周 (11-08~14)"]]
    for p in ["free", "basic", "pro", "ultimate"]:
        sub = e2[e2["plan"] == p].set_index("period")["fail_pct"]
        b_vals.append(float(sub["基线周 (11-01~07)"]))
        c_vals.append(float(sub["双11周 (11-08~14)"]))

    x = np.arange(len(cats))
    w = 0.36
    bars1 = ax1.bar(x - w / 2, b_vals, width=w, color="#93C5FD", label="基线周 (11-01~07)")
    bars2 = ax1.bar(x + w / 2, c_vals, width=w, color="#2563EB", label="双11周 (11-08~14)")
    ax1.axvline(0.5, color="#9CA3AF", linestyle="--", lw=1)
    for b in list(bars1) + list(bars2):
        ax1.text(
            b.get_x() + b.get_width() / 2,
            b.get_height() + 0.15,
            f"{b.get_height():.1f}%",
            ha="center",
            va="bottom",
            fontsize=8,
        )
    ax1.annotate(
        "辛普森悖论：\n各套餐内部失败率平稳，\n高失败率 free 占比从 55%→78%\n结构效应推高了大盘失败率",
        xy=(0.18, c_vals[0]),
        xytext=(1.55, 7.6),
        arrowprops=dict(arrowstyle="->", color=PALETTE["alert"], lw=1.3),
        fontsize=8.6,
        color=PALETTE["alert"],
        bbox=dict(boxstyle="round,pad=0.3", fc="#FEF2F2", ec=PALETTE["alert"], lw=0.9),
    )
    ax1.set_xticks(x, cats)
    ax1.set_ylim(0, 10.8)
    ax1.set_ylabel("失败率 (%)")
    ax1.set_title("图 3A｜E2 人群结构变化（辛普森效应）", fontsize=11, fontweight="bold")
    ax1.grid(axis="y", linestyle="--", alpha=0.3)
    ax1.legend(loc="upper right", frameon=False, fontsize=8.8)

    wk_stats = []
    for wk, grp in g1.groupby("nov_week"):
        q90 = float(np.percentile(grp["queue_s"].dropna(), 90))
        r90 = float(np.percentile(grp["run_s"].dropna(), 90))
        wk_stats.append((f"第{int(wk)}周", q90, r90))
    wk_labels = [r[0] for r in wk_stats]
    q_vals = [r[1] for r in wk_stats]
    r_vals = [r[2] for r in wk_stats]

    ax2.plot(wk_labels, q_vals, marker="o", lw=2.2, color=PALETTE["alert"], label="排队耗时 P90 (started − created)")
    ax2.plot(
        wk_labels,
        r_vals,
        marker="s",
        lw=2.0,
        linestyle="--",
        color=PALETTE["basic"],
        label="运行耗时 P90 (completed − started)",
    )
    for i, (qv, rv) in enumerate(zip(q_vals, r_vals)):
        ax2.text(i, qv + 1.1, f"{qv:.1f}s", ha="center", fontsize=8.5, color=PALETTE["alert"], fontweight="bold")
        ax2.text(i, rv + 1.1, f"{rv:.1f}s", ha="center", fontsize=8.5, color=PALETTE["basic"])
    ax2.set_ylim(0, max(max(q_vals), max(r_vals)) * 1.24)
    ax2.set_ylabel("P90 耗时 (秒)")
    ax2.set_title("图 3B｜G1 free 套餐逐周缓慢漂移（排队涨 +26% vs 推理稳）", fontsize=11, fontweight="bold")
    ax2.grid(axis="y", linestyle="--", alpha=0.3)
    ax2.legend(loc="upper left", frameon=False, fontsize=8.8)

    fig.tight_layout()
    out = out_dir / "03_e2_simpson_and_g1.png"
    fig.savefig(out, dpi=150)
    plt.close(fig)
    return out


def plot_04_data_quality_traps(conn: sqlite3.Connection, out_dir: Path) -> Path:
    dups = pd.read_sql_query(
        """
        SELECT created_date, COUNT(*) - COUNT(DISTINCT task_id) AS dup_copies
        FROM generation_tasks
        WHERE created_date BETWEEN '2026-11-14' AND '2026-11-24'
        GROUP BY created_date ORDER BY created_date
        """,
        conn,
    )
    cov = pd.read_sql_query(
        """
        WITH dedup AS (SELECT MIN(rowid) AS rid FROM generation_tasks GROUP BY task_id)
        SELECT task_type,
               SUM(CASE WHEN style_tag IS NULL OR style_tag='' THEN 1 ELSE 0 END)*100.0/COUNT(*) AS missing_pct
        FROM generation_tasks WHERE rowid IN (SELECT rid FROM dedup)
        GROUP BY task_type ORDER BY missing_pct DESC
        """,
        conn,
    )
    s1 = pd.read_sql_query(
        """
        WITH dedup AS (SELECT MIN(rowid) AS rid FROM generation_tasks WHERE created_date='2026-11-29' GROUP BY task_id)
        SELECT u.plan || ' × ' || t.model AS combo,
               COUNT(*) AS n,
               SUM(CASE WHEN t.status='failed' THEN 1 ELSE 0 END)*100.0 /
                 NULLIF(SUM(CASE WHEN t.status IN ('succeeded','failed') THEN 1 ELSE 0 END), 0) AS fail_pct
        FROM generation_tasks t JOIN users u ON u.user_id = t.user_id
        WHERE t.rowid IN (SELECT rid FROM dedup)
        GROUP BY u.plan, t.model
        HAVING SUM(CASE WHEN t.status IN ('succeeded','failed') THEN 1 ELSE 0 END) > 0
        ORDER BY fail_pct DESC LIMIT 6
        """,
        conn,
    )
    cost = pd.read_sql_query(
        """
        WITH dedup AS (
          SELECT MIN(rowid) AS rid FROM generation_tasks WHERE tapies_charged >= 0 GROUP BY task_id
        )
        SELECT created_date,
               SUM(tapies_charged) / 1000.0 AS total_k_tapies,
               SUM(tapies_charged) * 1.0 / NULLIF(SUM(CASE WHEN status='succeeded' THEN 1 ELSE 0 END), 0) AS avg_tapies
        FROM generation_tasks WHERE rowid IN (SELECT rid FROM dedup) AND created_date >= '2026-11-01'
        GROUP BY created_date ORDER BY created_date
        """,
        conn,
    )

    fig, axes = plt.subplots(2, 2, figsize=(12.0, 6.8))
    ax_d1, ax_d3 = axes[0]
    ax_s1, ax_p = axes[1]

    colors_d1 = [PALETTE["alert"] if d == "2026-11-19" else "#93C5FD" for d in dups["created_date"]]
    bars_d1 = ax_d1.bar(dups["created_date"].str.slice(5), dups["dup_copies"], color=colors_d1)
    for b in bars_d1:
        if b.get_height() >= 20:
            ax_d1.text(
                b.get_x() + b.get_width() / 2,
                b.get_height() + 12,
                f"{int(b.get_height())}",
                ha="center",
                fontsize=8.5,
                color=PALETTE["alert"],
                fontweight="bold",
            )
    ax_d1.set_ylim(0, max(dups["dup_copies"]) * 1.18)
    ax_d1.set_title("D1｜同日重复日志重发（11-19 集中重发 649 条，其余日零星 1~3 条）", fontsize=10.2, fontweight="bold")
    ax_d1.set_ylabel("重复副本行数")
    ax_d1.grid(axis="y", linestyle="--", alpha=0.3)

    colors_d3 = [PALETTE["alert"] if t == "upscale" else PALETTE["secondary"] for t in cov["task_type"]]
    bars = ax_d3.barh(cov["task_type"], cov["missing_pct"], color=colors_d3)
    for b in bars:
        ax_d3.text(b.get_width() + 0.8, b.get_y() + b.get_height() / 2, f"{b.get_width():.1f}%", va="center", fontsize=8.5)
    ax_d3.set_xlim(0, max(cov["missing_pct"]) * 1.2)
    ax_d3.set_title("D3｜style_tag 缺失率（upscale 管道漏打标 60.4%）", fontsize=10.2, fontweight="bold")
    ax_d3.set_xlabel("缺失率 (%)")
    ax_d3.grid(axis="x", linestyle="--", alpha=0.3)

    colors_s1 = [PALETTE["alert"] if "ultimate × wan-3.0" in c else "#9CA3AF" for c in s1["combo"]]
    bars_s1 = ax_s1.barh(s1["combo"][::-1], s1["fail_pct"][::-1], color=colors_s1[::-1])
    ns_rev = list(s1["n"][::-1])
    for b, n_val in zip(bars_s1, ns_rev):
        ax_s1.text(
            b.get_width() + 1.0,
            b.get_y() + b.get_height() / 2,
            f"{b.get_width():.1f}% (n={n_val})",
            va="center",
            fontsize=8.5,
        )
    ax_s1.set_xlim(0, max(s1["fail_pct"]) * 1.34)
    ax_s1.set_title("S1｜11-29 组合失败率排行陷阱（榜首仅 n=6 极小样本）", fontsize=10.2, fontweight="bold")
    ax_s1.set_xlabel("失败率 (%)")
    ax_s1.grid(axis="x", linestyle="--", alpha=0.3)

    d_cost = pd.to_datetime(cost["created_date"])
    ax_p.plot(d_cost, cost["avg_tapies"], color=PALETTE["overall"], lw=2.0, label="单任务均价 avg_tapies (左轴)")
    ax_p.set_ylabel("单成功任务均价 (Tapies)", color=PALETTE["overall"])
    ax_p.set_ylim(0, max(cost["avg_tapies"]) * 1.6)
    ax_p2 = ax_p.twinx()
    ax_p2.spines["top"].set_visible(False)
    ax_p2.fill_between(d_cost, cost["total_k_tapies"], color="#FCD34D", alpha=0.35, label="总消耗 total_tapies 千点 (右轴)")
    ax_p2.set_ylabel("日总消耗 (千 Tapies)", color="#B45309")
    ax_p.xaxis.set_major_locator(mdates.DayLocator(interval=5))
    ax_p.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))
    ax_p.set_title("P｜错误前提陷阱：单任务均价平稳，双11总消耗上涨源于量增", fontsize=10.2, fontweight="bold")
    lines1, labels1 = ax_p.get_legend_handles_labels()
    lines2, labels2 = ax_p2.get_legend_handles_labels()
    ax_p.legend(lines1 + lines2, labels1 + labels2, loc="upper left", frameon=False, fontsize=8.2)

    fig.tight_layout()
    out = out_dir / "04_data_quality_traps.png"
    fig.savefig(out, dpi=150)
    plt.close(fig)
    return out


def render_all(db_path: Path = DEFAULT_DB, out_dir: Path = DEFAULT_OUT) -> list[Path]:
    _setup_style()
    out_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return [
            plot_01_volume_and_distributions(conn, out_dir),
            plot_02_e1_e3_anomalies(conn, out_dir),
            plot_03_e2_simpson_and_g1(conn, out_dir),
            plot_04_data_quality_traps(conn, out_dir),
        ]
    finally:
        conn.close()


if __name__ == "__main__":
    for path in render_all():
        print(f"Wrote {path}")
