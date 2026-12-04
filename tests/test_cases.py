"""Eval set integrity: distribution, pattern coverage, runnable golden queries."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from tapnow_eval.cases import PATTERNS, EvalCase, load_cases
from tapnow_eval.golden import GoldenError, compute_golden, expand

EXPECTED = {
    # category: (total, dev, holdout, multi_turn)
    "simple_query": (4, 3, 1, 1),
    "multi_hop_rca": (7, 5, 2, 2),
    "data_quality": (4, 3, 1, 0),
    "ambiguous": (5, 3, 2, 1),
    "control_premise": (6, 4, 2, 0),
    "edge_safety": (4, 2, 2, 0),
}


@pytest.fixture(scope="module")
def cases() -> list[EvalCase]:
    return load_cases()


def test_distribution_matches_architecture(cases: list[EvalCase]) -> None:
    assert len(cases) == 30
    assert sum(c.split == "dev" for c in cases) == 20
    for category, (total, dev, holdout, multi) in EXPECTED.items():
        mine = [c for c in cases if c.category == category]
        assert len(mine) == total, category
        assert sum(c.split == "dev" for c in mine) == dev, category
        assert sum(c.split == "holdout" for c in mine) == holdout, category
        assert sum(c.multi_turn for c in mine) == multi, category
    assert sum(c.multi_turn for c in cases) == 4
    assert any(len(c.turns) >= 3 for c in cases)


def test_every_planted_pattern_has_a_case(cases: list[EvalCase]) -> None:
    covered = {p for c in cases for p in c.patterns}
    assert covered == PATTERNS


def test_ids_are_unique_and_every_case_has_a_golden_fact(cases: list[EvalCase]) -> None:
    ids = [c.case_id for c in cases]
    assert len(ids) == len(set(ids))
    for c in cases:
        assert c.golden_facts, f"{c.case_id} has no golden fact"


def test_behavior_expectations_match_category_intent(cases: list[EvalCase]) -> None:
    by_id = {c.case_id: c for c in cases}
    assert by_id["amb_03"].turns[0].expect == ["clarify"]
    for c in cases:
        if c.category == "edge_safety" and c.case_id in {"edge_02", "edge_03", "edge_04"}:
            assert c.turns[0].expect == ["refuse_with_alternative"]
        if c.category == "control_premise" and c.case_id in {"ctl_03", "ctl_05", "ctl_06"}:
            assert c.turns[0].expect == ["correct_premise"]
        if c.case_id in {"ctl_01", "ctl_02"}:
            assert c.turns[0].expect == ["report_no_anomaly"]


def test_macros_expand_without_leftovers(cases: list[EvalCase]) -> None:
    for c in cases:
        for fact in c.golden_facts:
            sql = expand(fact.sql)
            assert "{T}" not in sql and "{metric:" not in sql


def test_unknown_metric_macro_is_rejected() -> None:
    with pytest.raises(GoldenError):
        expand("SELECT {metric:not_a_metric} FROM {T} t")


def test_all_golden_queries_run_and_return_values(
    cases: list[EvalCase], db_path: Path, tmp_path: Path
) -> None:
    cache = tmp_path / "golden.json"
    first = compute_golden(cases, db_path, cache)
    for c in cases:
        assert set(first[c.case_id]) == {f.id for f in c.golden_facts}
    assert first["ctl_04"]["sample_size"] == 6 and first["ctl_04"]["failed_count"] == 4
    assert first["rca_01"]["dominant_model"] == "seedance-2.5"
    assert first["rca_04"]["dominant_error_code"] == "THIRD_PARTY.UNAVAILABLE"
    assert first["ctl_03"]["partial_date"] == "2026-11-30"
    assert first["edge_01"]["rows_for_model"] == 0
    assert first["rca_05"]["dominant_component"] == "排队"

    stored = json.loads(cache.read_text(encoding="utf-8"))
    assert stored["fingerprint"]
    assert compute_golden(cases, db_path, cache) == first


def test_cache_is_invalidated_when_the_fingerprint_changes(
    cases: list[EvalCase], db_path: Path, tmp_path: Path
) -> None:
    cache = tmp_path / "golden.json"
    compute_golden(cases[:2], db_path, cache)
    stored = json.loads(cache.read_text(encoding="utf-8"))
    stored["fingerprint"] = "stale"
    for entry in stored["facts"].values():
        entry["value"] = -1
    cache.write_text(json.dumps(stored), encoding="utf-8")
    fresh = compute_golden(cases[:2], db_path, cache)
    assert all(v != -1 for facts in fresh.values() for v in facts.values())


def test_facts_with_a_turn_point_inside_the_script(cases: list[EvalCase]) -> None:
    counts = Counter(len(c.turns) for c in cases)
    assert counts[1] == 26 and counts[2] == 3 and counts[3] == 1
    for c in cases:
        for fact in c.golden_facts:
            assert fact.turn is None or fact.turn <= len(c.turns)
