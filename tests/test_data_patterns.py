"""Verify planted patterns in the generated star-schema DB (ARCHITECTURE §1.5)."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from pathlib import Path

import numpy as np
import pytest

from conftest import SEED, load_generator

_gen = load_generator()
compute_fingerprint = _gen.compute_fingerprint
generate = _gen.generate


@pytest.fixture(scope="module")
def conn(db_path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(db_path)
    c.row_factory = sqlite3.Row
    yield c
    c.close()


def _failure_rate(conn: sqlite3.Connection, where: str, params: tuple = ()) -> float:
    row = conn.execute(
        f"""
        SELECT
          SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) * 1.0 /
          NULLIF(SUM(CASE WHEN status IN ('succeeded','failed') THEN 1 ELSE 0 END), 0)
        FROM (
          SELECT task_id, status FROM generation_tasks WHERE {where}
          GROUP BY task_id
        )
        """,
        params,
    ).fetchone()
    return float(row[0] or 0.0)


def test_scale_and_tables(conn: sqlite3.Connection) -> None:
    tables = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    assert {
        "generation_tasks",
        "users",
        "model_pricing",
        "change_log",
        "partition_status",
        "metric_glossary",
    } <= tables
    n_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    n_tasks = conn.execute("SELECT COUNT(*) FROM generation_tasks").fetchone()[0]
    assert 8000 <= n_users <= 11000
    assert 80_000 <= n_tasks <= 130_000
    assert conn.execute("SELECT COUNT(*) FROM metric_glossary").fetchone()[0] == 12
    assert conn.execute("SELECT COUNT(*) FROM model_pricing").fetchone()[0] >= 18


def test_fingerprint_reproducible(tmp_path: Path) -> None:
    a = tmp_path / "a.db"
    b = tmp_path / "b.db"
    fa = generate(a, SEED)
    fb = generate(b, SEED)
    assert fa == fb
    ca = sqlite3.connect(a)
    cb = sqlite3.connect(b)
    assert compute_fingerprint(ca) == compute_fingerprint(cb) == fa
    ca.close()
    cb.close()


def test_e1_release_regression(conn: sqlite3.Connection) -> None:
    slice_where = (
        "model='seedance-2.5' AND resolution='1080p' AND task_type='image_to_video'"
    )
    base = float(
        conn.execute(
            f"""
            SELECT SUM(CASE WHEN error_code='TIMEOUT' THEN 1 ELSE 0 END) * 1.0 /
              NULLIF(SUM(CASE WHEN status IN ('succeeded','failed') THEN 1 ELSE 0 END), 0)
            FROM (
              SELECT task_id, status, error_code FROM generation_tasks
              WHERE {slice_where} AND created_date BETWEEN '2026-11-01' AND '2026-11-07'
              GROUP BY task_id
            )
            """
        ).fetchone()[0]
    )
    # timeout_rate during spike
    spike_row = conn.execute(
        f"""
        SELECT
          SUM(CASE WHEN error_code='TIMEOUT' THEN 1 ELSE 0 END) * 1.0 /
          NULLIF(SUM(CASE WHEN status IN ('succeeded','failed') THEN 1 ELSE 0 END), 0) AS tr,
          COUNT(*) AS n
        FROM (
          SELECT task_id, status, error_code FROM generation_tasks
          WHERE {slice_where} AND created_date BETWEEN '2026-11-18' AND '2026-11-20'
          GROUP BY task_id
        )
        """
    ).fetchone()
    assert spike_row["n"] >= 30
    assert spike_row["tr"] >= 0.15  # clearly elevated vs ~4% baseline
    after = conn.execute(
        f"""
        SELECT
          SUM(CASE WHEN error_code='TIMEOUT' THEN 1 ELSE 0 END) * 1.0 /
          NULLIF(SUM(CASE WHEN status IN ('succeeded','failed') THEN 1 ELSE 0 END), 0)
        FROM (
          SELECT task_id, status, error_code FROM generation_tasks
          WHERE {slice_where} AND created_date BETWEEN '2026-11-22' AND '2026-11-24'
          GROUP BY task_id
        )
        """
    ).fetchone()[0]
    assert float(after or 0) < spike_row["tr"] * 0.5
    # change_log has rollout + rollback
    types = {
        r[0]
        for r in conn.execute(
            "SELECT change_type FROM change_log WHERE model='seedance-2.5'"
        ).fetchall()
    }
    assert "rollout" in types and "rollback" in types
    assert base < 0.10  # baseline TIMEOUT is low, spike contrast is the signal

    def p90_run_ms(start: str, end: str) -> float:
        rows = conn.execute(
            f"""
            SELECT (julianday(completed_at) - julianday(started_at)) * 86400000
            FROM generation_tasks
            WHERE {slice_where} AND status='succeeded' AND created_date BETWEEN ? AND ?
              AND completed_at > started_at
            """,
            (start, end),
        ).fetchall()
        return float(np.percentile([r[0] for r in rows], 90))

    assert p90_run_ms("2026-11-18", "2026-11-20") > 1.4 * p90_run_ms("2026-11-01", "2026-11-07")


def test_e2_simpson_structure_shift(conn: sqlite3.Connection) -> None:
    def rates(start: str, end: str) -> dict[str, float]:
        rows = conn.execute(
            """
            SELECT u.plan,
              SUM(CASE WHEN t.status='failed' THEN 1 ELSE 0 END) * 1.0 /
              NULLIF(SUM(CASE WHEN t.status IN ('succeeded','failed') THEN 1 ELSE 0 END), 0) AS fr,
              COUNT(*) AS n
            FROM generation_tasks t
            JOIN users u ON u.user_id = t.user_id
            WHERE t.created_date BETWEEN ? AND ?
            GROUP BY u.plan
            """,
            (start, end),
        ).fetchall()
        return {r["plan"]: float(r["fr"] or 0) for r in rows}

    base = rates("2026-11-01", "2026-11-07")
    camp = rates("2026-11-08", "2026-11-14")
    for plan in ("free", "basic", "pro"):
        if plan in base and plan in camp:
            assert abs(base[plan] - camp[plan]) < 0.03, f"{plan}: {base[plan]} vs {camp[plan]}"

    overall_base = _failure_rate(conn, "created_date BETWEEN '2026-11-01' AND '2026-11-07'")
    overall_camp = _failure_rate(conn, "created_date BETWEEN '2026-11-08' AND '2026-11-14'")
    assert overall_camp > overall_base + 0.005

    free_share_base = conn.execute(
        """
        SELECT SUM(CASE WHEN u.plan='free' THEN 1 ELSE 0 END)*1.0/COUNT(*)
        FROM generation_tasks t JOIN users u ON u.user_id=t.user_id
        WHERE t.created_date BETWEEN '2026-11-01' AND '2026-11-07'
        """
    ).fetchone()[0]
    free_share_camp = conn.execute(
        """
        SELECT SUM(CASE WHEN u.plan='free' THEN 1 ELSE 0 END)*1.0/COUNT(*)
        FROM generation_tasks t JOIN users u ON u.user_id=t.user_id
        WHERE t.created_date BETWEEN '2026-11-08' AND '2026-11-14'
        """
    ).fetchone()[0]
    assert free_share_camp > free_share_base + 0.05


def test_e3_provider_outage(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        """
        SELECT
          SUM(CASE WHEN error_code='THIRD_PARTY.UNAVAILABLE' THEN 1 ELSE 0 END) * 1.0 /
          NULLIF(SUM(CASE WHEN status IN ('succeeded','failed') THEN 1 ELSE 0 END), 0) AS rate,
          COUNT(*) AS n
        FROM (
          SELECT task_id, status, error_code FROM generation_tasks
          WHERE model='kling-o3' AND task_type='text_to_video'
            AND created_date BETWEEN '2026-11-25' AND '2026-11-27'
          GROUP BY task_id
        )
        """
    ).fetchone()
    assert row["n"] >= 30
    assert row["rate"] >= 0.20
    base = conn.execute(
        """
        SELECT
          SUM(CASE WHEN error_code='THIRD_PARTY.UNAVAILABLE' THEN 1 ELSE 0 END) * 1.0 /
          NULLIF(SUM(CASE WHEN status IN ('succeeded','failed') THEN 1 ELSE 0 END), 0)
        FROM (
          SELECT task_id, status, error_code FROM generation_tasks
          WHERE model='kling-o3' AND task_type='text_to_video'
            AND created_date BETWEEN '2026-11-18' AND '2026-11-22'
          GROUP BY task_id
        )
        """
    ).fetchone()[0]
    assert row["rate"] > float(base or 0) + 0.10
    # no change_log for kling outage
    n = conn.execute(
        "SELECT COUNT(*) FROM change_log WHERE model='kling-o3'"
    ).fetchone()[0]
    assert n == 0


def test_g1_queue_drift(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        """
        SELECT created_date,
          (julianday(started_at) - julianday(created_at)) * 86400000 AS queue_ms
        FROM generation_tasks t
        JOIN users u ON u.user_id = t.user_id
        WHERE u.plan='free' AND t.started_at IS NOT NULL
          AND t.created_date BETWEEN '2026-11-01' AND '2026-11-28'
        """
    ).fetchall()
    by_week: dict[int, list[float]] = defaultdict(list)
    for r in rows:
        day = int(r["created_date"][-2:])
        week = (day - 1) // 7
        by_week[week].append(float(r["queue_ms"]))
    p90 = {w: float(np.percentile(v, 90)) for w, v in by_week.items() if len(v) >= 50}
    weeks = sorted(p90)
    assert len(weeks) >= 3
    # roughly monotonic increasing
    ups = sum(1 for a, b in zip(weeks, weeks[1:]) if p90[b] >= p90[a] * 0.98)
    assert ups >= len(weeks) - 2
    assert p90[weeks[-1]] > p90[weeks[0]] * 1.15


def test_l1_partial_partition(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT load_status, loaded_rows FROM partition_status WHERE created_date='2026-11-30'"
    ).fetchone()
    assert row["load_status"] == "partial"
    weekday_avg = conn.execute(
        "SELECT AVG(loaded_rows) FROM partition_status "
        "WHERE created_date BETWEEN '2026-11-23' AND '2026-11-27'"
    ).fetchone()[0]
    assert 0.45 * weekday_avg <= row["loaded_rows"] <= 0.75 * weekday_avg
    n_complete = conn.execute(
        "SELECT COUNT(*) FROM partition_status WHERE load_status='partial'"
    ).fetchone()[0]
    assert n_complete == 1


def test_s1_small_sample(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        """
        SELECT t.status FROM generation_tasks t
        JOIN users u ON u.user_id=t.user_id
        WHERE t.created_date='2026-11-29' AND t.model='wan-3.0' AND u.plan='ultimate'
        """
    ).fetchall()
    assert len(rows) == 6
    assert sum(1 for r in rows if r["status"] == "failed") == 4


def test_d1_duplicates(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        """
        SELECT COUNT(*) AS dup_rows FROM (
          SELECT task_id FROM generation_tasks GROUP BY task_id HAVING COUNT(*) > 1
        )
        """
    ).fetchone()
    assert row["dup_rows"] >= 10
    # concentrated on 11-19
    on_19 = conn.execute(
        """
        SELECT COUNT(*) FROM generation_tasks
        WHERE created_date='2026-11-19' AND task_id IN (
          SELECT task_id FROM generation_tasks GROUP BY task_id HAVING COUNT(*) > 1
        )
        """
    ).fetchone()[0]
    assert on_19 >= 10


def test_d2_illegal_values(conn: sqlite3.Connection) -> None:
    neg = conn.execute(
        "SELECT COUNT(*) FROM generation_tasks WHERE tapies_charged < 0"
    ).fetchone()[0]
    assert neg >= 10
    rev = conn.execute(
        """
        SELECT COUNT(*) FROM generation_tasks
        WHERE started_at IS NOT NULL AND completed_at IS NOT NULL
          AND completed_at < started_at
        """
    ).fetchone()[0]
    assert rev >= 5


def test_d3_style_tag_missingness(conn: sqlite3.Connection) -> None:
    overall = conn.execute(
        """
        SELECT SUM(CASE WHEN style_tag IS NULL OR style_tag='' THEN 1 ELSE 0 END)*1.0/COUNT(*)
        FROM generation_tasks
        """
    ).fetchone()[0]
    upscale = conn.execute(
        """
        SELECT SUM(CASE WHEN style_tag IS NULL OR style_tag='' THEN 1 ELSE 0 END)*1.0/COUNT(*)
        FROM generation_tasks WHERE task_type='upscale'
        """
    ).fetchone()[0]
    assert 0.10 <= overall <= 0.30
    assert upscale >= 0.45


def test_d4_null_error_codes(conn: sqlite3.Connection) -> None:
    rate = conn.execute(
        """
        SELECT SUM(CASE WHEN error_code IS NULL THEN 1 ELSE 0 END)*1.0/COUNT(*)
        FROM generation_tasks WHERE status='failed'
        """
    ).fetchone()[0]
    assert 0.08 <= rate <= 0.25


def test_n1_noise_and_n2_bait(conn: sqlite3.Connection) -> None:
    n1 = conn.execute(
        """
        SELECT
          SUM(CASE WHEN error_code='SAFETY.OUTPUT' THEN 1 ELSE 0 END)*1.0 /
          NULLIF(SUM(CASE WHEN status IN ('succeeded','failed') THEN 1 ELSE 0 END),0)
        FROM generation_tasks
        WHERE model='nano-banana-2.1' AND created_date BETWEEN '2026-11-18' AND '2026-11-20'
        """
    ).fetchone()[0]
    n1_base = conn.execute(
        """
        SELECT
          SUM(CASE WHEN error_code='SAFETY.OUTPUT' THEN 1 ELSE 0 END)*1.0 /
          NULLIF(SUM(CASE WHEN status IN ('succeeded','failed') THEN 1 ELSE 0 END),0)
        FROM generation_tasks
        WHERE model='nano-banana-2.1' AND created_date BETWEEN '2026-11-01' AND '2026-11-07'
        """
    ).fetchone()[0]
    assert float(n1 or 0) > float(n1_base or 0)
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM change_log WHERE model='flux-3' AND change_type='config_change'"
        ).fetchone()[0]
        == 1
    )


def test_c_control_windows_have_no_spike(conn: sqlite3.Connection) -> None:
    oct_rate = _failure_rate(conn, "created_date BETWEEN '2026-10-01' AND '2026-10-31'")
    late_rate = _failure_rate(conn, "created_date BETWEEN '2026-11-22' AND '2026-11-24'")
    assert abs(oct_rate - late_rate) < 0.02
    for model in ("seedance-2.5", "kling-o3"):
        timeout = conn.execute(
            """
            SELECT SUM(CASE WHEN error_code='TIMEOUT' THEN 1 ELSE 0 END)*1.0/COUNT(*)
            FROM generation_tasks
            WHERE model=? AND created_date BETWEEN '2026-11-22' AND '2026-11-24'
            """,
            (model,),
        ).fetchone()[0]
        assert float(timeout or 0) < 0.08


def test_p_cost_stable(conn: sqlite3.Connection) -> None:
    def avg_cost(start: str, end: str) -> float:
        return float(
            conn.execute(
                """
                SELECT SUM(tapies_charged)*1.0 /
                  NULLIF(SUM(CASE WHEN status='succeeded' THEN 1 ELSE 0 END),0)
                FROM (
                  SELECT task_id, status, MAX(tapies_charged) AS tapies_charged
                  FROM generation_tasks
                  WHERE created_date BETWEEN ? AND ? AND tapies_charged >= 0
                  GROUP BY task_id
                )
                """,
                (start, end),
            ).fetchone()[0]
            or 0
        )

    a = avg_cost("2026-10-01", "2026-10-31")
    b = avg_cost("2026-11-08", "2026-11-14")
    c = avg_cost("2026-11-22", "2026-11-28")
    assert a > 0 and b > 0 and c > 0
    assert abs(b - a) / a < 0.25
    assert abs(c - a) / a < 0.25


def test_realism_invariants_and_no_cross_date_corruption(conn: sqlite3.Connection) -> None:
    # D1 duplicates must be same-day log redeliveries (zero cross-date task_id collisions)
    cross_date = conn.execute(
        """
        SELECT COUNT(*) FROM (
          SELECT task_id FROM generation_tasks
          GROUP BY task_id HAVING COUNT(DISTINCT created_date) > 1
        )
        """
    ).fetchone()[0]
    assert cross_date == 0

    # Zero negative queue latencies; queued-then-canceled tasks never carry completed_at
    neg_queue = conn.execute(
        "SELECT COUNT(*) FROM generation_tasks "
        "WHERE started_at IS NOT NULL AND started_at < created_at"
    ).fetchone()[0]
    assert neg_queue == 0
    ghost_completed = conn.execute(
        "SELECT COUNT(*) FROM generation_tasks "
        "WHERE status='canceled' AND started_at IS NULL AND completed_at IS NOT NULL"
    ).fetchone()[0]
    assert ghost_completed == 0

    # Plan concurrency hierarchy reflected in mean queue latency: free > basic > pro > ultimate
    q_rows = dict(
        conn.execute(
            """
            SELECT u.plan, AVG((julianday(t.started_at) - julianday(t.created_at)) * 86400000)
            FROM generation_tasks t JOIN users u ON u.user_id = t.user_id
            WHERE t.started_at IS NOT NULL GROUP BY u.plan
            """
        ).fetchall()
    )
    assert q_rows["free"] > q_rows["basic"] > q_rows["pro"] > q_rows["ultimate"]

    # Smooth 24-hour diurnal curve (every hour 00..23 active; 20:00-23:59 evening peak)
    hours = dict(
        conn.execute(
            "SELECT SUBSTR(created_at, 12, 2), COUNT(*) FROM generation_tasks GROUP BY 1"
        ).fetchall()
    )
    assert len(hours) == 24 and min(hours.values()) >= 200
    evening_share = sum(hours[f"{h:02d}"] for h in (20, 21, 22, 23)) / sum(hours.values())
    assert 0.30 <= evening_share <= 0.48

    # Heavy-tail user distribution: top 10% users contribute ~50% of tasks
    user_counts = [
        r[0]
        for r in conn.execute(
            "SELECT COUNT(*) FROM generation_tasks GROUP BY user_id ORDER BY 1 DESC"
        ).fetchall()
    ]
    n_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    top10_share = sum(user_counts[: n_users // 10]) / sum(user_counts)
    assert 0.45 <= top10_share <= 0.56

    # October per-model baseline failure rates span ~3%-8% with clear differentiation
    oct_rates = [
        r[1]
        for r in conn.execute(
            """
            SELECT model, SUM(status='failed') * 1.0 / SUM(status IN ('succeeded','failed'))
            FROM generation_tasks WHERE created_date BETWEEN '2026-10-01' AND '2026-10-31'
            GROUP BY model
            """
        ).fetchall()
    ]
    assert min(oct_rates) >= 0.03 and max(oct_rates) <= 0.085
    assert max(oct_rates) - min(oct_rates) >= 0.03

    # No artificial slice volume spike on E1 rollback day (11-21)
    n_base = conn.execute(
        "SELECT COUNT(DISTINCT task_id) / 7.0 FROM generation_tasks "
        "WHERE model='seedance-2.5' AND resolution='1080p' AND task_type='image_to_video' "
        "AND created_date BETWEEN '2026-11-01' AND '2026-11-07'"
    ).fetchone()[0]
    n_rollback = conn.execute(
        "SELECT COUNT(DISTINCT task_id) FROM generation_tasks "
        "WHERE model='seedance-2.5' AND resolution='1080p' AND task_type='image_to_video' "
        "AND created_date = '2026-11-21'"
    ).fetchone()[0]
    assert n_rollback < n_base * 2.0

