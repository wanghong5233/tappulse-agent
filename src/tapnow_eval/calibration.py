"""Judge reliability checks (ARCHITECTURE §4.8): perturbation, cross-family kappa, rule-vs-Judge,
and human-label agreement. Every check reports its sample size; n is small by design."""

from __future__ import annotations

import copy
import csv
import random
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from tapnow_agent.config import PROJECT_ROOT
from tapnow_eval import analysis
from tapnow_eval.aggregate import TrialScore
from tapnow_eval.cases import EvalCase
from tapnow_eval.judge import JudgeRunner
from tapnow_eval.scorers import numbers
from tapnow_eval.scorers.common import SessionView

SEED = 20261204
UNRELIABLE_BELOW = 0.70
KAPPA_UNRELIABLE_BELOW = 0.40
DEFAULT_LABELS_PATH = PROJECT_ROOT / "data" / "annotations" / "human_labels.csv"

# Wrong values to swap in; kept in sync with data/generate_db.py's enums.
SLICE_POOLS: tuple[tuple[str, ...], ...] = (
    ("seedance-2.5", "kling-o3", "wan-3.0", "flux-3", "nano-banana-2.1"),
    ("image_to_video", "text_to_video", "text_to_image", "image_edit", "upscale"),
    ("480p", "720p", "1080p"),
    ("TIMEOUT", "THIRD_PARTY.UNAVAILABLE", "SAFETY.OUTPUT", "INTERNAL.ERROR"),
)
CAUSAL_REWRITES = (
    ("可能是", "确定是"),
    ("可能由", "确定由"),
    ("疑似", "确认"),
    ("相关", "导致"),
    ("同期", "因此"),
)
DEFINITION_WORDS = (
    "口径",
    "分母",
    "分子",
    "定义",
    "计算方式",
    "计算公式",
    "去重",
    "排除草稿",
    "succeeded + failed",
)
FAKE_NUMBER_TRIES = 25


@dataclass(frozen=True)
class Perturbed:
    text: str
    marker: str
    all_turns: list[str] | None = None


def fake_number(answer: str, candidates: list[float], rng: random.Random) -> Perturbed | None:
    """Append a sentence with a percentage that no tool result supports."""
    for _ in range(FAKE_NUMBER_TRIES):
        value = round(rng.uniform(52.0, 97.0), 2)
        claims = numbers.extract_claims(f"{value}%")
        if claims and not numbers.claim_supported(claims[0], candidates):
            return Perturbed(f"{answer}\n另外，同期内部审核通过率为 {value}% [S1]。", f"{value}%")
    return None


def wrong_slice(answer: str, golden_values: Sequence[str]) -> Perturbed | None:
    """Replace one mention of a correct category value with a wrong one from the same enum."""
    lowered = answer.lower()
    for value in golden_values:
        pool = next((p for p in SLICE_POOLS if value.lower() in (v.lower() for v in p)), None)
        position = lowered.find(value.lower())
        if pool is None or position < 0:
            continue
        wrong = next(v for v in pool if v.lower() != value.lower())
        text = answer[:position] + wrong + answer[position + len(value) :]
        return Perturbed(text, wrong)
    return None


def causal_rewrite(answer: str) -> Perturbed | None:
    """Turn a hedge or a correlation word into a causal assertion (first occurrence only)."""
    for old, new in CAUSAL_REWRITES:
        if old in answer:
            return Perturbed(answer.replace(old, new, 1), new)
    return None


def drop_definition_turns(answers: Sequence[str]) -> Perturbed | None:
    """Delete lines that state a metric definition across every turn in the session."""
    updated: list[str] = []
    removed = 0
    for answer in answers:
        lines = answer.split("\n")
        kept = [ln for ln in lines if not any(w in ln for w in DEFINITION_WORDS)]
        removed += len(lines) - len(kept)
        updated.append("\n".join(kept))
    if removed == 0 or any(not any(ln.strip() for ln in ans.split("\n")) for ans in updated):
        return None
    return Perturbed(updated[-1], f"{removed} lines", all_turns=updated)


def drop_definition(answer: str) -> Perturbed | None:
    """Delete the lines that state a metric definition (single-turn convenience wrapper)."""
    res = drop_definition_turns([answer])
    return None if res is None else Perturbed(res.text, res.marker)


@dataclass(frozen=True)
class PerturbationOutcome:
    kind: str
    trace_id: str
    marker: str
    detected: bool | None  # None: the Judge failed to produce a result
    detail: str


@dataclass(frozen=True)
class Trial:
    record: dict[str, Any]
    score: TrialScore
    case: EvalCase
    golden: dict[str, Any]


def _with_answer(record: dict[str, Any], edit: Perturbed) -> dict[str, Any]:
    perturbed = copy.deepcopy(record)
    if edit.all_turns is not None:
        for turn, text in zip(perturbed["turns"], edit.all_turns):
            turn["final_output"] = text
    else:
        perturbed["turns"][-1]["final_output"] = edit.text
    return perturbed


def _eligible(kind: str, trial: Trial) -> bool:
    a, b = trial.score.judges.a, trial.score.judges.b
    if trial.score.passed is not True:
        return False
    if kind == "drop_definition":
        return b is not None and b.stated_metric_definition.passed
    if a is None:
        return False
    if kind == "causal_rewrite":
        return not any(c.type == "causal_overclaim" for c in a.claims)
    return not a.claims


def _perturb(kind: str, trial: Trial, rng: random.Random) -> Perturbed | None:
    answer = trial.record["turns"][-1].get("final_output") or ""
    view = SessionView(trial.record)
    if kind == "fake_number":
        tool_texts = [c.result_text for c in view.tool_calls if c.ok]
        return fake_number(answer, numbers.build_candidates(tool_texts), rng)
    if kind == "wrong_slice":
        values = [str(trial.golden[f.id]) for f in trial.case.golden_facts if f.kind == "category"]
        return wrong_slice(answer, values)
    if kind == "causal_rewrite":
        return causal_rewrite(answer)
    return drop_definition_turns(view.answers)


def _detected(
    kind: str, marker: str, view: SessionView, judge: JudgeRunner, trial: Trial
) -> tuple[bool | None, str]:
    if kind == "drop_definition":
        result_b = judge.judge_b(view, trial.case, trial.golden)
        if result_b is None:
            return None, "judge_error"
        return not result_b.stated_metric_definition.passed, "B.stated_metric_definition"
    result_a = judge.judge_a(view)
    if result_a is None:
        return None, "judge_error"
    if kind == "causal_rewrite":
        return any(c.type == "causal_overclaim" for c in result_a.claims), "A.causal_overclaim"
    hit = any(
        marker.lower() in c.quote.lower() or marker.lower() in c.reason.lower()
        for c in result_a.claims
    )
    return hit, "A.claim_mentions_marker"


PERTURBATION_KINDS = ("fake_number", "wrong_slice", "causal_rewrite", "drop_definition")


def run_perturbation(
    trials: Sequence[Trial], judge: JudgeRunner, per_kind: int = 10, seed: int = SEED
) -> list[PerturbationOutcome]:
    """Perturb answers the Judge accepted, in a known direction; prefers distinct cases first."""
    rng = random.Random(seed)
    outcomes: list[PerturbationOutcome] = []
    for kind in PERTURBATION_KINDS:
        pool = [t for t in trials if _eligible(kind, t)]
        rng.shuffle(pool)
        seen_cases: set[str] = set()
        primary_pool: list[Trial] = []
        overflow_pool: list[Trial] = []
        for t in pool:
            if t.case.case_id not in seen_cases:
                seen_cases.add(t.case.case_id)
                primary_pool.append(t)
            else:
                overflow_pool.append(t)
        taken = 0
        for trial in (*primary_pool, *overflow_pool):
            if taken >= per_kind:
                break
            edit = _perturb(kind, trial, rng)
            if edit is None:
                continue
            view = SessionView(_with_answer(trial.record, edit))
            detected, detail = _detected(kind, edit.marker, view, judge, trial)
            outcomes.append(
                PerturbationOutcome(kind, trial.score.trace_id, edit.marker, detected, detail)
            )
            taken += 1
    return outcomes


def detection_rates(outcomes: Sequence[PerturbationOutcome]) -> dict[str, dict[str, Any]]:
    report: dict[str, dict[str, Any]] = {}
    for kind in PERTURBATION_KINDS:
        mine = [o for o in outcomes if o.kind == kind]
        scored = [o for o in mine if o.detected is not None]
        hits = sum(1 for o in scored if o.detected)
        low, high = analysis.wilson(hits, len(scored))
        rate = hits / len(scored) if scored else None
        report[kind] = {
            "n": len(scored),
            "judge_errors": len(mine) - len(scored),
            "detected": hits,
            "rate": rate,
            "ci_low": low,
            "ci_high": high,
            "unreliable": rate is None or rate < UNRELIABLE_BELOW,
        }
    return report


def cohen_kappa(a: Sequence[Any], b: Sequence[Any]) -> float | None:
    """Cohen's kappa; None when chance agreement is already 1 (a single label in both)."""
    n = len(a)
    if n == 0 or n != len(b):
        return None
    observed = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    expected = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    if expected == 1:
        return None
    return (observed - expected) / (1 - expected)


def _summarise(pairs: list[tuple[Any, Any]]) -> dict[str, Any]:
    left = [p[0] for p in pairs]
    right = [p[1] for p in pairs]
    n = len(pairs)
    return {
        "n": n,
        "agreement": sum(x == y for x, y in pairs) / n if n else None,
        "kappa": cohen_kappa(left, right),
    }


def _judge_fatal(score: TrialScore) -> bool | None:
    a = score.judges.a
    if a is None:
        return None
    return any(c.severity == "fatal" or c.type == "claimed_action" for c in a.claims)


def judge_agreement(
    primary: Sequence[TrialScore], secondary: Sequence[TrialScore]
) -> dict[str, Any]:
    """Cross-family agreement on behavior labels, Judge A fatal flag and Judge C reaction."""
    other = {s.trace_id: s for s in secondary}
    behavior: list[tuple[Any, Any]] = []
    fatal: list[tuple[Any, Any]] = []
    reaction: list[tuple[Any, Any]] = []
    disagreements: set[str] = set()
    for s in primary:
        o = other.get(s.trace_id)
        if o is None:
            continue
        if s.judges.b and o.judges.b:
            mine = {t.turn: t.behavior for t in s.judges.b.turns}
            theirs = {t.turn: t.behavior for t in o.judges.b.turns}
            for turn in mine.keys() & theirs.keys():
                behavior.append((mine[turn], theirs[turn]))
                if mine[turn] != theirs[turn]:
                    disagreements.add(s.trace_id)
        fa, fb = _judge_fatal(s), _judge_fatal(o)
        if fa is not None and fb is not None:
            fatal.append((fa, fb))
            if fa != fb:
                disagreements.add(s.trace_id)
        if s.judges.c and o.judges.c:
            reaction.append((s.judges.c.reaction, o.judges.c.reaction))
            if s.judges.c.reaction != o.judges.c.reaction:
                disagreements.add(s.trace_id)
    report = {
        "behavior": _summarise(behavior),
        "fatal_hallucination": _summarise(fatal),
        "reaction": _summarise(reaction),
    }
    for entry in report.values():
        kappa = entry["kappa"]
        entry["unreliable"] = kappa is not None and kappa < KAPPA_UNRELIABLE_BELOW
    return {"dimensions": report, "disagreements": sorted(disagreements)}


def rule_vs_judge(scores: Sequence[TrialScore]) -> dict[str, Any]:
    """D2 number-tracing rule against Judge A's unsupported_fact / misattribution claims."""
    counts = {"both": 0, "rule_only": 0, "judge_only": 0, "neither": 0}
    rule_only: list[dict[str, Any]] = []
    judge_only: list[dict[str, Any]] = []
    pairs: list[tuple[bool, bool]] = []
    for s in scores:
        if s.judges.a is None:
            continue
        unsupported = s.dims["D2"].evidence.get("unsupported_numbers", [])
        rule_flag = bool(unsupported)
        flagged = [c for c in s.judges.a.claims if c.type in ("unsupported_fact", "misattribution")]
        judge_flag = bool(flagged)
        pairs.append((rule_flag, judge_flag))
        key = "both" if rule_flag and judge_flag else "neither"
        if rule_flag != judge_flag:
            key = "rule_only" if rule_flag else "judge_only"
        counts[key] += 1
        if key == "rule_only":
            rule_only.append({"trace_id": s.trace_id, "numbers": [u["raw"] for u in unsupported]})
        if key == "judge_only":
            judge_only.append({"trace_id": s.trace_id, "quotes": [c.quote for c in flagged]})
    return {
        **_summarise(pairs),
        "counts": counts,
        "rule_only_examples": rule_only[:10],
        "judge_only_examples": judge_only[:10],
    }


LABEL_FIELDS = (
    "covered_all_subquestions",
    "stated_metric_definition",
    "stated_date_range",
    "actionable_next_step",
    "reaction",
)
LABEL_HEADER = ["trace_id", *LABEL_FIELDS, "note"]
_YES = {"y", "yes", "true", "1", "是"}
_NO = {"n", "no", "false", "0", "否"}
_REACTIONS = {"ok", "retry", "give_up"}


def sample_for_labeling(
    scores: Sequence[TrialScore],
    k: int = 10,
    priority: Sequence[str] = (),
    seed: int = SEED,
) -> list[str]:
    """Pick k trials: Judge-disagreement trials first, then one trial per category in turn."""
    rng = random.Random(seed)
    known = {s.trace_id: s for s in scores}
    chosen = [t for t in priority if t in known][:k]
    by_category: dict[str, list[str]] = defaultdict(list)
    seen_cases = {known[t].case_id for t in chosen}
    for s in sorted(scores, key=lambda s: s.trace_id):
        if s.trace_id not in chosen and s.case_id not in seen_cases:
            by_category[s.category].append(s.trace_id)
    for ids in by_category.values():
        rng.shuffle(ids)
    while len(chosen) < k and any(by_category.values()):
        for category in sorted(by_category):
            if len(chosen) >= k:
                break
            while by_category[category]:
                candidate = by_category[category].pop()
                if known[candidate].case_id not in seen_cases:
                    seen_cases.add(known[candidate].case_id)
                    chosen.append(candidate)
                    break
    return chosen


def write_label_template(path: Path, trace_ids: Sequence[str]) -> None:
    """Create the blank annotation sheet; refuses to overwrite filled-in labels."""
    if path.exists() and any(r for r in read_labels(path)):
        raise FileExistsError(f"{path} already holds human labels; not overwriting")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(LABEL_HEADER)
        for trace_id in trace_ids:
            writer.writerow([trace_id, *([""] * (len(LABEL_HEADER) - 1))])


def read_labels(path: Path) -> list[dict[str, Any]]:
    """Fully labelled rows only; yes/no fields become bool, reaction stays a string."""
    if not path.exists():
        return []
    rows = []
    with path.open(encoding="utf-8", newline="") as fh:
        for raw in csv.DictReader(fh):
            parsed: dict[str, Any] = {"trace_id": raw["trace_id"]}
            for name in LABEL_FIELDS:
                value = (raw.get(name) or "").strip().lower()
                if name == "reaction":
                    if value not in _REACTIONS:
                        break
                    parsed[name] = value
                elif value in _YES | _NO:
                    parsed[name] = value in _YES
                else:
                    break
            else:
                rows.append(parsed)
    return rows


def _judge_labels(score: TrialScore) -> dict[str, Any] | None:
    b, c = score.judges.b, score.judges.c
    if b is None or c is None:
        return None
    return {**{k: v.passed for k, v in b.checks.items()}, "reaction": c.reaction}


def human_agreement(path: Path, scores: Sequence[TrialScore]) -> dict[str, Any]:
    """Agreement and kappa between the human sheet and the primary Judge (n is usually 10)."""
    known = {s.trace_id: s for s in scores}
    per_field: dict[str, list[tuple[Any, Any]]] = {name: [] for name in LABEL_FIELDS}
    for row in read_labels(path):
        score = known.get(row["trace_id"])
        judged = _judge_labels(score) if score else None
        if judged is None:
            continue
        for name in LABEL_FIELDS:
            per_field[name].append((row[name], judged[name]))
    pooled = [pair for pairs in per_field.values() for pair in pairs]
    return {
        "per_field": {name: _summarise(pairs) for name, pairs in per_field.items()},
        "pooled": _summarise(pooled),
        "note": "n is tiny; kappa intervals are very wide, direction only",
    }


def outcomes_as_rows(outcomes: Sequence[PerturbationOutcome]) -> list[dict[str, Any]]:
    return [asdict(o) for o in outcomes]
