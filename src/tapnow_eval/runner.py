"""Run every eval case N times against the Agent and append sessions to sessions.jsonl.

Multi-turn cases are scripted: the user turns come verbatim from the case file, so the
only randomness in a trial is the Agent's own (ARCHITECTURE §4.2).
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tapnow_agent.config import DEFAULT_DB_PATH
from tapnow_agent.llm import ChatClient
from tapnow_agent.loop import Agent
from tapnow_agent.prompts import DEFAULT_PROMPT_VERSION, load_system_prompt
from tapnow_agent.tools.catalog import build_registry
from tapnow_agent.trace import scan_for_secrets, write_manifest
from tapnow_eval.cases import EvalCase

logger = logging.getLogger(__name__)

DEFAULT_TRIALS = 3
SESSIONS_FILE = "sessions.jsonl"


@dataclass(frozen=True)
class RunSpec:
    run_version: str
    out_dir: Path
    trials: int = DEFAULT_TRIALS
    workers: int = 4
    db_path: Path = DEFAULT_DB_PATH
    prompt_version: str = DEFAULT_PROMPT_VERSION


def _completed_keys(
    sessions_path: Path, expected_fingerprint: str | None = None
) -> set[tuple[str, int]]:
    if not sessions_path.exists():
        return set()
    done = set()
    with sessions_path.open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            rec = json.loads(line)
            rec_fp = (rec.get("run_config") or {}).get("data_fingerprint")
            if expected_fingerprint and rec_fp and rec_fp != expected_fingerprint:
                raise ValueError(
                    f"{sessions_path} 包含旧库 data_fingerprint {rec_fp[:12]}，"
                    f"与当前数据库 {expected_fingerprint[:12]} 不一致；"
                    "请更换 --run-version 或清理旧目录"
                )
            if rec["status"] == "completed":
                done.add((rec["case_id"], rec["trial"]))
    return done


def run_session(
    case: EvalCase, trial: int, llm: ChatClient, spec: RunSpec, prompt: str
) -> dict[str, Any]:
    """One scripted session; a crash is recorded (status=crashed), not raised."""
    registry = build_registry(spec.db_path)
    try:
        agent = Agent(
            llm,
            registry,
            prompt,
            run_version=spec.run_version,
            prompt_version=spec.prompt_version,
            trace_path=None,
            case_id=case.case_id,
            trial=trial,
            input_source="case_script",
        )
        try:
            with agent:
                for turn in case.turns:
                    agent.run_turn(turn.user)
        except Exception:  # batch boundary: the crash is kept as eval data, not raised
            logger.exception("session crashed: %s trial %s", case.case_id, trial)
        assert agent.record is not None
        return agent.record
    finally:
        registry.close()


def run_cases(
    cases: list[EvalCase],
    spec: RunSpec,
    llm_factory: Callable[[], ChatClient],
    on_done: Callable[[dict[str, Any]], None] | None = None,
) -> list[dict[str, Any]]:
    """Run all (case, trial) pairs not yet completed; returns the new records.

    A fresh LLM client per session keeps usage and retry bookkeeping isolated across threads.
    """
    spec.out_dir.mkdir(parents=True, exist_ok=True)
    sessions_path = spec.out_dir / SESSIONS_FILE
    prompt = load_system_prompt(spec.prompt_version)

    registry = build_registry(spec.db_path)
    try:
        probe = llm_factory()
        manifest_config = Agent(
            probe, registry, prompt, run_version=spec.run_version
        ).trace.run_config
        done = _completed_keys(sessions_path, manifest_config.get("data_fingerprint"))
        write_manifest(
            spec.out_dir / "run_manifest.json", prompt, registry.schemas, manifest_config
        )
    finally:
        registry.close()

    todo = [(c, t) for c in cases for t in range(1, spec.trials + 1) if (c.case_id, t) not in done]

    write_lock = threading.Lock()
    records: list[dict[str, Any]] = []

    def work(item: tuple[EvalCase, int]) -> dict[str, Any]:
        case, trial = item
        record = run_session(case, trial, llm_factory(), spec, prompt)
        line = json.dumps(record, ensure_ascii=False)
        scan_for_secrets(line)
        with write_lock:
            with sessions_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            records.append(record)
            if on_done:
                on_done(record)
        return record

    with ThreadPoolExecutor(max_workers=spec.workers) as pool:
        list(pool.map(work, todo))
    return records
