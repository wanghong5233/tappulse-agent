"""Generate tappulse.db: star schema + planted patterns (ARCHITECTURE §1)."""

from __future__ import annotations

import argparse
import hashlib
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tapnow_agent.config import AS_OF_DATE, DATA_END, DATA_SEED, DATA_START  # noqa: E402
from tapnow_agent.tools.semantic import write_glossary  # noqa: E402

TZ = timezone(timedelta(hours=8))
SNAPSHOT_AT = datetime(2026, 12, 1, 2, 0, 0, tzinfo=TZ)

IMAGE_MODELS = ("nano-banana-2.1", "flux-3")
VIDEO_MODELS = ("seedance-2.5", "kling-o3", "wan-3.0", "minimax-h3")
ALL_MODELS = IMAGE_MODELS + VIDEO_MODELS + ("tapnow-upscale",)

IMG_RES = ("1k", "2k", "4k")
VID_RES = ("480p", "720p", "1080p")
STYLE_TAGS = ("cinematic", "anime", "product", "portrait", "abstract", "illustration")

PLAN_WEIGHTS = {"free": 0.55, "basic": 0.25, "pro": 0.15, "ultimate": 0.05}
PLAN_FAIL = {"free": 0.09, "basic": 0.05, "pro": 0.04, "ultimate": 0.03}
PLAN_QUEUE_BASE_MS = {"free": 12_000, "basic": 4_000, "pro": 1_500, "ultimate": 400}

PRICING = [
    # model, provider, media_type, resolution, billing_unit, tapies_rate
    ("nano-banana-2.1", "Google", "image", "1k", "per_image", 4),
    ("nano-banana-2.1", "Google", "image", "2k", "per_image", 8),
    ("nano-banana-2.1", "Google", "image", "4k", "per_image", 16),
    ("flux-3", "Black Forest Labs", "image", "1k", "per_image", 5),
    ("flux-3", "Black Forest Labs", "image", "2k", "per_image", 10),
    ("flux-3", "Black Forest Labs", "image", "4k", "per_image", 20),
    ("seedance-2.5", "ByteDance", "video", "480p", "per_second", 20),
    ("seedance-2.5", "ByteDance", "video", "720p", "per_second", 35),
    ("seedance-2.5", "ByteDance", "video", "1080p", "per_second", 55),
    ("kling-o3", "Kuaishou", "video", "480p", "per_second", 10),
    ("kling-o3", "Kuaishou", "video", "720p", "per_second", 18),
    ("kling-o3", "Kuaishou", "video", "1080p", "per_second", 30),
    ("wan-3.0", "Alibaba", "video", "480p", "per_second", 12),
    ("wan-3.0", "Alibaba", "video", "720p", "per_second", 22),
    ("wan-3.0", "Alibaba", "video", "1080p", "per_second", 36),
    ("minimax-h3", "MiniMax", "video", "480p", "per_second", 14),
    ("minimax-h3", "MiniMax", "video", "720p", "per_second", 24),
    ("minimax-h3", "MiniMax", "video", "1080p", "per_second", 40),
    ("tapnow-upscale", "TapNow", "image", "2k", "per_image", 3),
    ("tapnow-upscale", "TapNow", "image", "4k", "per_image", 6),
]
RATE_LOOKUP = {(r[0], r[3]): r[5] for r in PRICING}

SCHEMA_SQL = """
CREATE TABLE users (
    user_id TEXT PRIMARY KEY,
    signup_date TEXT NOT NULL,
    plan TEXT NOT NULL,
    acquisition_channel TEXT NOT NULL
);
CREATE TABLE model_pricing (
    model TEXT NOT NULL,
    provider TEXT NOT NULL,
    media_type TEXT NOT NULL,
    resolution TEXT NOT NULL,
    billing_unit TEXT NOT NULL,
    tapies_rate REAL NOT NULL,
    PRIMARY KEY (model, resolution)
);
CREATE TABLE change_log (
    event_id TEXT PRIMARY KEY,
    event_time TEXT NOT NULL,
    change_type TEXT NOT NULL,
    model TEXT,
    scope TEXT,
    rollout_pct REAL,
    note TEXT
);
CREATE TABLE partition_status (
    created_date TEXT PRIMARY KEY,
    load_status TEXT NOT NULL,
    loaded_rows INTEGER NOT NULL,
    loaded_at TEXT NOT NULL
);
CREATE TABLE generation_tasks (
    task_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    created_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT,
    canvas_mode TEXT NOT NULL,
    trigger_source TEXT NOT NULL,
    task_type TEXT NOT NULL,
    model TEXT NOT NULL,
    resolution TEXT NOT NULL,
    duration_s INTEGER,
    num_outputs INTEGER NOT NULL,
    is_draft INTEGER NOT NULL,
    status TEXT NOT NULL,
    error_code TEXT,
    retry_count INTEGER NOT NULL,
    tapies_charged REAL NOT NULL,
    style_tag TEXT
);
CREATE INDEX idx_tasks_date ON generation_tasks(created_date);
CREATE INDEX idx_tasks_model ON generation_tasks(model);
CREATE INDEX idx_tasks_status ON generation_tasks(status);
CREATE INDEX idx_tasks_user ON generation_tasks(user_id);
CREATE INDEX idx_tasks_task_id ON generation_tasks(task_id);
"""


def daterange(start: date, end: date) -> list[date]:
    days: list[date] = []
    cur = start
    while cur <= end:
        days.append(cur)
        cur += timedelta(days=1)
    return days


def parse_date(s: str) -> date:
    return date.fromisoformat(s)


def week_index_nov(d: date) -> int:
    """0-based week index within November 2026 (for G1 drift)."""
    if d.month != 11:
        return 0
    return (d.day - 1) // 7


def create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript("DROP TABLE IF EXISTS generation_tasks;")
    for t in ("users", "model_pricing", "change_log", "partition_status", "metric_glossary"):
        conn.execute(f"DROP TABLE IF EXISTS {t};")
    conn.executescript(SCHEMA_SQL)
    write_glossary(conn)
    conn.executemany(
        """
        INSERT INTO model_pricing
        (model, provider, media_type, resolution, billing_unit, tapies_rate)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        PRICING,
    )
    change_rows = [
        (
            "chg_001",
            "2026-11-05T10:00:00+08:00",
            "config_change",
            "flux-3",
            "default_params",
            None,
            "N2 bait: unrelated config tweak with no metric impact",
        ),
        (
            "chg_002",
            "2026-11-17T09:00:00+08:00",
            "rollout",
            "seedance-2.5",
            "1080p",
            30.0,
            "E1: gray rollout of seedance-2.5 1080p to 30% users",
        ),
        (
            "chg_003",
            "2026-11-21T08:00:00+08:00",
            "rollback",
            "seedance-2.5",
            "1080p",
            0.0,
            "E1: rollback of seedance-2.5 1080p gray rollout",
        ),
    ]
    conn.executemany(
        """
        INSERT INTO change_log
        (event_id, event_time, change_type, model, scope, rollout_pct, note)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        change_rows,
    )


def generate_users(rng: np.random.Generator, n_base: int = 6500, n_campaign: int = 2500) -> list[tuple]:
    users: list[tuple] = []
    plans = list(PLAN_WEIGHTS.keys())
    plan_p = np.array(list(PLAN_WEIGHTS.values()), dtype=float)
    start = parse_date(DATA_START)
    campaign_start = date(2026, 11, 8)

    for i in range(n_base):
        uid = f"u_{i:05d}"
        # Most organic users exist before October so early days keep volume.
        if rng.random() < 0.75:
            signup = start - timedelta(days=int(rng.integers(1, 120)))
        else:
            signup = start + timedelta(days=int(rng.integers(0, 40)))
        plan = str(rng.choice(plans, p=plan_p))
        channel = str(rng.choice(["organic", "referral"], p=[0.7, 0.3]))
        users.append((uid, signup.isoformat(), plan, channel))

    for i in range(n_campaign):
        uid = f"u_c_{i:05d}"
        signup = campaign_start + timedelta(days=int(rng.integers(0, 7)))
        # campaign users skew free
        plan = str(rng.choice(plans, p=[0.85, 0.10, 0.04, 0.01]))
        users.append((uid, signup.isoformat(), plan, "campaign_1111"))
    return users


def _pick_model_task(rng: np.random.Generator) -> tuple[str, str, str, int | None, int, int]:
    """Return model, task_type, resolution, duration_s, num_outputs, is_draft."""
    kind = rng.choice(["image", "video", "upscale"], p=[0.42, 0.50, 0.08])
    if kind == "image":
        model = str(rng.choice(IMAGE_MODELS, p=[0.55, 0.45]))
        task_type = str(rng.choice(["text_to_image", "image_edit"], p=[0.7, 0.3]))
        resolution = str(rng.choice(IMG_RES, p=[0.5, 0.35, 0.15]))
        return model, task_type, resolution, None, int(rng.choice([1, 2, 4], p=[0.7, 0.2, 0.1])), 0
    if kind == "upscale":
        resolution = str(rng.choice(["2k", "4k"], p=[0.6, 0.4]))
        return "tapnow-upscale", "upscale", resolution, None, 1, 0
    model = str(rng.choice(VIDEO_MODELS, p=[0.35, 0.30, 0.20, 0.15]))
    task_type = str(rng.choice(["image_to_video", "text_to_video"], p=[0.55, 0.45]))
    is_draft = int(rng.random() < 0.12)
    resolution = "480p" if is_draft else str(rng.choice(VID_RES, p=[0.45, 0.35, 0.20]))
    duration_s = int(rng.choice([5, 8, 10], p=[0.5, 0.35, 0.15]))
    return model, task_type, resolution, duration_s, 1, is_draft


def _charge(model: str, resolution: str, duration_s: int | None, num_outputs: int, status: str, error_code: str | None) -> float:
    rate = RATE_LOOKUP[(model, resolution)]
    if duration_s is None:
        full = rate * num_outputs
    else:
        full = rate * duration_s * num_outputs
    if status == "succeeded":
        return float(full)
    if status == "canceled":
        return 0.0
    # failed: SAFETY.INPUT not refunded
    if error_code == "SAFETY.INPUT":
        return float(full)
    return 0.0


def _outcome(
    rng: np.random.Generator,
    *,
    plan: str,
    model: str,
    task_type: str,
    resolution: str,
    day: date,
    user_hash: int,
) -> tuple[str, str | None, int, int]:
    """Return status, error_code, retry_count, run_ms_multiplier_x10 (10=1.0x)."""
    base_fail = PLAN_FAIL[plan]
    # free users get more SAFETY.INPUT / ASSET.INVALID
    cancel_p = 0.03
    # G1: longer free-tier queues push cancellations up slightly
    if plan == "free":
        cancel_p += 0.004 * week_index_nov(day)

    # --- planted pattern overrides ---
    # E1: seedance-2.5 × 1080p × image_to_video TIMEOUT spike 11-18..11-20 (gray 30%)
    e1_window = date(2026, 11, 18) <= day <= date(2026, 11, 20)
    e1_eligible = (
        model == "seedance-2.5"
        and resolution == "1080p"
        and task_type == "image_to_video"
        and e1_window
        and (user_hash % 100) < 30
    )
    if e1_eligible:
        if rng.random() < 0.30:
            return "failed", "TIMEOUT", int(rng.integers(1, 4)), 18
        # survivors also slower
        run_mult = 18
    else:
        run_mult = 10

    # E1 baseline TIMEOUT ~4% on that slice outside spike (and gray rollout day 11-17 mild)
    if (
        model == "seedance-2.5"
        and resolution == "1080p"
        and task_type == "image_to_video"
        and not e1_eligible
    ):
        if rng.random() < 0.04:
            return "failed", "TIMEOUT", int(rng.integers(0, 3)), 10

    # E3: kling-o3 × text_to_video THIRD_PARTY.UNAVAILABLE surge 11-25..11-27
    if model == "kling-o3" and task_type == "text_to_video" and date(2026, 11, 25) <= day <= date(2026, 11, 27):
        if rng.random() < 0.35:
            return "failed", "THIRD_PARTY.UNAVAILABLE", int(rng.integers(2, 5)), 10

    # N1: nano-banana SAFETY.OUTPUT mild rise 11-18..11-20
    if model == "nano-banana-2.1" and date(2026, 11, 18) <= day <= date(2026, 11, 20):
        if rng.random() < 0.08:
            return "failed", "SAFETY.OUTPUT", 0, 10

    # cancel
    if rng.random() < cancel_p:
        return "canceled", None, 0, run_mult

    if rng.random() < base_fail:
        if plan == "free":
            code = str(rng.choice(
                ["SAFETY.INPUT", "ASSET.INVALID", "INTERNAL", "TIMEOUT", "SAFETY.OUTPUT"],
                p=[0.35, 0.25, 0.20, 0.10, 0.10],
            ))
        else:
            code = str(rng.choice(
                ["INTERNAL", "TIMEOUT", "SAFETY.OUTPUT", "ASSET.INVALID", "SAFETY.INPUT", "THIRD_PARTY.UNAVAILABLE"],
                p=[0.30, 0.20, 0.15, 0.15, 0.10, 0.10],
            ))
        # D4: ~15% failed have NULL error_code
        if rng.random() < 0.15:
            code = None  # type: ignore[assignment]
        retry = int(rng.integers(0, 3)) if code in {"TIMEOUT", "THIRD_PARTY.UNAVAILABLE", "INTERNAL", None} else 0
        return "failed", code, retry, run_mult

    return "succeeded", None, int(rng.integers(0, 2)) if rng.random() < 0.05 else 0, run_mult


def _timestamps(
    rng: np.random.Generator,
    day: date,
    plan: str,
    status: str,
    run_mult_x10: int,
    model: str,
    duration_s: int | None,
    resolution: str,
) -> tuple[str, str | None, str | None]:
    # peak evening hours
    if rng.random() < 0.35:
        hour = int(rng.integers(20, 23))
    else:
        hour = int(rng.choice([9, 10, 11, 14, 15, 16, 17, 18, 19, 22], p=None))
    minute = int(rng.integers(0, 60))
    second = int(rng.integers(0, 60))
    created = datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=TZ)

    # G1: free queue latency drifts +8%/week in November
    queue_base = PLAN_QUEUE_BASE_MS[plan]
    if plan == "free" and day.month == 11:
        queue_base = int(queue_base * (1.08 ** week_index_nov(day)))
    queue_ms = max(0, int(rng.lognormal(np.log(max(queue_base, 1)), 0.45)))

    if status == "canceled" and rng.random() < 0.4:
        # canceled while queued
        return created.isoformat(), None, (created + timedelta(milliseconds=queue_ms // 2)).isoformat()

    started = created + timedelta(milliseconds=queue_ms)
    # run time
    if duration_s is not None:
        run_base = 3_000 + duration_s * 800
        if resolution == "1080p":
            run_base = int(run_base * 1.4)
    else:
        run_base = 2_500
    run_ms = max(200, int(rng.lognormal(np.log(run_base), 0.4) * (run_mult_x10 / 10.0)))
    completed = started + timedelta(milliseconds=run_ms)

    # D2: ~0.2% reversed timestamps
    if rng.random() < 0.002 and status == "succeeded":
        return created.isoformat(), completed.isoformat(), started.isoformat()

    return created.isoformat(), started.isoformat(), completed.isoformat()


def _style_tag(rng: np.random.Generator, task_type: str) -> str | None:
    # D3: overall ~18% missing; upscale ~60%; others ~8%
    miss_p = 0.60 if task_type == "upscale" else 0.08
    if rng.random() < miss_p:
        return None
    return str(rng.choice(STYLE_TAGS))


def daily_volume(day: date, rng: np.random.Generator) -> int:
    # Target ~95k tasks over 61 days after signup filtering and L1 cut.
    base = 1750
    if day.weekday() >= 5:
        base = int(base * 1.25)
    # E2: free surge 11-08..11-14 → overall volume up
    if date(2026, 11, 8) <= day <= date(2026, 11, 14):
        base = int(base * 1.55)
    noise = int(rng.normal(0, 80))
    return max(1000, base + noise)


def generate_tasks(
    rng: np.random.Generator,
    users: list[tuple],
) -> list[tuple]:
    # heavy-tail activity: top 10% get half the weight
    n = len(users)
    ranks = np.arange(n)
    rng.shuffle(ranks)
    weights = np.ones(n, dtype=float)
    top = max(1, n // 10)
    weights[ranks[:top]] = 5.0
    weights /= weights.sum()

    user_ids = [u[0] for u in users]
    user_plan = {u[0]: u[2] for u in users}
    user_signup = {u[0]: parse_date(u[1]) for u in users}
    user_hash = {u[0]: int(hashlib.md5(u[0].encode()).hexdigest()[:8], 16) for u in users}

    days = daterange(parse_date(DATA_START), parse_date(DATA_END))
    tasks: list[tuple] = []
    task_seq = 0

    # Pre-build pool indices for sampling
    user_idx = np.arange(n)

    for day in days:
        vol = daily_volume(day, rng)
        # L1: 11-30 only ~60% loaded
        if day == date(2026, 11, 30):
            vol = int(vol * 0.60)

        # E2: bias toward free users during campaign window
        day_weights = weights.copy()
        if date(2026, 11, 8) <= day <= date(2026, 11, 14):
            for i, uid in enumerate(user_ids):
                if user_plan[uid] == "free":
                    day_weights[i] *= 2.2
            day_weights /= day_weights.sum()

        chosen = rng.choice(user_idx, size=vol, replace=True, p=day_weights)

        for ui in chosen:
            uid = user_ids[int(ui)]
            if user_signup[uid] > day:
                continue
            plan = user_plan[uid]
            model, task_type, resolution, duration_s, num_outputs, is_draft = _pick_model_task(rng)

            # Boost seedance 1080p i2v presence during E1 window so spike is detectable
            if date(2026, 11, 17) <= day <= date(2026, 11, 21) and rng.random() < 0.08:
                model, task_type, resolution, duration_s = "seedance-2.5", "image_to_video", "1080p", 8
                is_draft = 0
                num_outputs = 1

            # E1 gray rollout: the new 1080p backend is only open to ~30% of users
            if (
                date(2026, 11, 17) <= day <= date(2026, 11, 20)
                and model == "seedance-2.5"
                and task_type == "image_to_video"
                and resolution == "1080p"
                and user_hash[uid] % 100 >= 30
            ):
                resolution = "720p"

            # Boost kling text2video during E3
            if date(2026, 11, 25) <= day <= date(2026, 11, 27) and rng.random() < 0.10:
                model, task_type, resolution, duration_s = "kling-o3", "text_to_video", "720p", 8
                is_draft = 0
                num_outputs = 1

            status, error_code, retry_count, run_mult = _outcome(
                rng,
                plan=plan,
                model=model,
                task_type=task_type,
                resolution=resolution,
                day=day,
                user_hash=user_hash[uid],
            )
            created_at, started_at, completed_at = _timestamps(
                rng, day, plan, status, run_mult, model, duration_s, resolution
            )
            tapies = _charge(model, resolution, duration_s, num_outputs, status, error_code)
            # D2: ~0.3% negative cost
            if rng.random() < 0.003:
                tapies = -abs(tapies) if tapies != 0 else -1.0

            style = _style_tag(rng, task_type)
            canvas_mode = str(rng.choice(["new", "classic"], p=[0.65, 0.35]))
            trigger_source = str(rng.choice(["canvas", "agent"], p=[0.8, 0.2]))

            task_id = f"t_{task_seq:07d}"
            task_seq += 1
            tasks.append(
                (
                    task_id,
                    uid,
                    day.isoformat(),
                    created_at,
                    started_at,
                    completed_at,
                    canvas_mode,
                    trigger_source,
                    task_type,
                    model,
                    resolution,
                    duration_s,
                    num_outputs,
                    is_draft,
                    status,
                    error_code,
                    retry_count,
                    tapies,
                    style,
                )
            )

    # S1: ultimate × wan-3.0 on 11-29 — exactly 6 tasks, 4 failed
    # Remove existing ultimate×wan-3.0 on 11-29 then inject controlled set
    ult_wan_users = [u[0] for u in users if u[2] == "ultimate"]
    if not ult_wan_users:
        # force a few ultimate users
        for i in range(5):
            users[i] = (users[i][0], users[i][1], "ultimate", users[i][3])
            ult_wan_users.append(users[i][0])
            user_plan[users[i][0]] = "ultimate"

    tasks = [
        t
        for t in tasks
        if not (
            t[2] == "2026-11-29"
            and t[9] == "wan-3.0"
            and user_plan.get(t[1]) == "ultimate"
        )
    ]
    s1_day = date(2026, 11, 29)
    for i in range(6):
        uid = ult_wan_users[i % len(ult_wan_users)]
        status = "failed" if i < 4 else "succeeded"
        error_code = "INTERNAL" if status == "failed" else None
        if status == "failed" and i == 0:
            error_code = None  # one NULL for D4 realism
        created_at, started_at, completed_at = _timestamps(
            rng, s1_day, "ultimate", status, 10, "wan-3.0", 8, "720p"
        )
        tapies = _charge("wan-3.0", "720p", 8, 1, status, error_code)
        task_id = f"t_s1_{i:02d}"
        tasks.append(
            (
                task_id,
                uid,
                s1_day.isoformat(),
                created_at,
                started_at,
                completed_at,
                "new",
                "canvas",
                "text_to_video",
                "wan-3.0",
                "720p",
                8,
                1,
                0,
                status,
                error_code,
                1 if status == "failed" else 0,
                tapies,
                "cinematic",
            )
        )

    # D1: duplicate ~0.8% of task_ids concentrated on 11-19
    nov19 = [i for i, t in enumerate(tasks) if t[2] == "2026-11-19"]
    n_dup = max(1, int(len(nov19) * 0.008 * len(tasks) / max(len(nov19), 1)))
    # simpler: duplicate 0.8% of all tasks but place copies with created_date 11-19
    n_dup = max(1, int(len(tasks) * 0.008))
    dup_src = rng.choice(len(tasks), size=min(n_dup, len(tasks)), replace=False)
    extras: list[tuple] = []
    for j, idx in enumerate(dup_src):
        src = list(tasks[int(idx)])
        # keep same task_id (duplicate key for D1)
        # force created_date to 11-19 for concentration
        src[2] = "2026-11-19"
        created = datetime(2026, 11, 19, 12, j % 60, j % 60, tzinfo=TZ)
        src[3] = created.isoformat()
        extras.append(tuple(src))
    tasks.extend(extras)

    return tasks


def write_partition_status(conn: sqlite3.Connection, tasks: list[tuple]) -> None:
    from collections import Counter

    counts = Counter(t[2] for t in tasks)
    rows = []
    for d in daterange(parse_date(DATA_START), parse_date(DATA_END)):
        ds = d.isoformat()
        n = counts.get(ds, 0)
        status = "partial" if d == date(2026, 11, 30) else "complete"
        loaded_at = SNAPSHOT_AT.isoformat() if d == date(2026, 11, 30) else (
            datetime(d.year, d.month, d.day, 2, 0, 0, tzinfo=TZ) + timedelta(days=1)
        ).isoformat()
        rows.append((ds, status, n, loaded_at))
    conn.executemany(
        "INSERT INTO partition_status (created_date, load_status, loaded_rows, loaded_at) VALUES (?, ?, ?, ?)",
        rows,
    )


def compute_fingerprint(conn: sqlite3.Connection) -> str:
    """SHA-256 over PK-sorted row contents for all tables (ARCHITECTURE §1.2)."""
    h = hashlib.sha256()
    tables = [
        ("users", "user_id"),
        ("model_pricing", "model, resolution"),
        ("change_log", "event_id"),
        ("partition_status", "created_date"),
        ("metric_glossary", "metric_key"),
        ("generation_tasks", "task_id, user_id, created_at, rowid"),
    ]
    for table, order in tables:
        h.update(table.encode())
        cur = conn.execute(f"SELECT * FROM {table} ORDER BY {order}")
        cols = [d[0] for d in cur.description]
        h.update("|".join(cols).encode())
        for row in cur:
            h.update(repr(tuple(row)).encode())
            h.update(b"\n")
    return h.hexdigest()


def generate(db_path: Path, seed: int) -> str:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    rng = np.random.default_rng(seed)
    conn = sqlite3.connect(db_path)
    try:
        create_schema(conn)
        users = generate_users(rng)
        conn.executemany(
            "INSERT INTO users (user_id, signup_date, plan, acquisition_channel) VALUES (?, ?, ?, ?)",
            users,
        )
        tasks = generate_tasks(rng, users)
        conn.executemany(
            """
            INSERT INTO generation_tasks (
                task_id, user_id, created_date, created_at, started_at, completed_at,
                canvas_mode, trigger_source, task_type, model, resolution, duration_s,
                num_outputs, is_draft, status, error_code, retry_count, tapies_charged, style_tag
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            tasks,
        )
        write_partition_status(conn, tasks)
        conn.commit()
        fp = compute_fingerprint(conn)
        meta = db_path.with_suffix(".fingerprint")
        meta.write_text(fp + "\n", encoding="utf-8")
        n_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        n_tasks = conn.execute("SELECT COUNT(*) FROM generation_tasks").fetchone()[0]
        print(f"Wrote {db_path}")
        print(f"users={n_users} tasks={n_tasks} fingerprint={fp}")
        print(f"AS_OF_DATE={AS_OF_DATE} range={DATA_START}..{DATA_END} seed={seed}")
        return fp
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=DATA_SEED)
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "tappulse.db")
    args = parser.parse_args()
    generate(args.out, args.seed)


if __name__ == "__main__":
    main()
