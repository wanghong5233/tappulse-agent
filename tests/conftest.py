"""Shared fixtures: one generated database per test session."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "data" / "generate_db.py"
DB_PATH = ROOT / "data" / "tappulse.db"
SEED = 20261204


def load_generator():
    spec = importlib.util.spec_from_file_location("generate_db", GENERATOR)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def db_path() -> Path:
    """Regenerate the database only when it is missing or older than the generator."""
    if not DB_PATH.exists() or DB_PATH.stat().st_mtime < GENERATOR.stat().st_mtime:
        load_generator().generate(DB_PATH, SEED)
    return DB_PATH
