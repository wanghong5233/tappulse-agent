"""Number and date extraction plus tolerance matching shared by the D2 and D3 rule scorers."""

from __future__ import annotations

import bisect
import itertools
import json
import re
from dataclasses import dataclass
from typing import Any

_CITATION = re.compile(r"\[S\d+(?:\s*[,，、]\s*S\d+)*\]")
_STEP_TOKEN = re.compile(r"S\d+")
_IDENTIFIER = re.compile(r"\b[A-Za-z][A-Za-z0-9._-]*[0-9][A-Za-z0-9._-]*\b|\b\d+[pPkK]\b")
_ISO_DATE = re.compile(r"(?<!\d)(20\d{2})-(\d{2})-(\d{2})(?!\d)")
_CN_FULL_DATE = re.compile(r"(?<!\d)(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]")
_CN_DATE = re.compile(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]")
_MD_DATE = re.compile(r"(?<![\d.-])(\d{1,2})-(\d{1,2})(?![\d.-])")
_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_PERCENT = re.compile(rf"(?<![A-Za-z0-9.])({_NUM})\s*%")
_POINTS = re.compile(rf"(?<![A-Za-z0-9.])({_NUM})\s*个百分点")
_UNIT = re.compile(
    rf"(?<![A-Za-z0-9.])({_NUM})\s*"
    r"(ms|毫秒|分钟|min|秒|s(?![A-Za-z])|条|次|个|单|笔|行|Tapies|tapies|任务|用户|倍)"
)
_RATIO = re.compile(r"(?<![A-Za-z0-9.])(0\.\d+)(?![A-Za-z0-9.%])")
_BARE = re.compile(rf"(?<![A-Za-z0-9.])({_NUM})(?![A-Za-z0-9.])")
_CONCLUSION = re.compile(r"(?:^|\n)#{1,4}\s*结论[^\n]*\n(.*?)(?=\n#{1,4}\s|\Z)", re.S)

_TIME_FACTORS = {"ms": 1.0, "毫秒": 1.0, "秒": 1000.0, "s": 1000.0, "分钟": 60000.0, "min": 60000.0}
MAX_PAIR_NUMBERS = 30
MAX_CROSS_RATES = 300


@dataclass(frozen=True)
class Claim:
    raw: str
    kind: str
    value: float
    decimals: int
    unit_factor: float = 1.0
    start: int = 0

    def readings(self) -> list[tuple[float, float]]:
        """(value, absolute rounding tolerance) pairs the claim may correspond to in a tool result.

        A time claim is compared as written, in milliseconds and in seconds, because tools
        report durations in either unit (duration_s columns, *_ms metrics).
        """
        tol = 0.5 * 10 ** (-self.decimals)
        if self.kind != "time":
            return [(self.value, tol)]
        in_ms = self.unit_factor
        return [
            (self.value, tol),
            (self.value * in_ms, tol * in_ms),
            (self.value * in_ms / 1000, tol * in_ms / 1000),
        ]


def _to_number(token: str) -> tuple[float, int]:
    clean = token.replace(",", "")
    decimals = len(clean.split(".")[1]) if "." in clean else 0
    return float(clean), decimals


def strip_markup(text: str) -> str:
    """Drop [S#] citations; blank model names and 1080p-style tokens so their digits don't count."""
    return _IDENTIFIER.sub(" ", _CITATION.sub(" ", text))


def extract_step_citations(text: str) -> set[str]:
    """Return every step id (e.g. 'S1', 'S2') cited inside [S...] brackets."""
    found: set[str] = set()
    for block in _CITATION.finditer(text):
        found.update(_STEP_TOKEN.findall(block.group(0)))
    return found


def extract_dates(text: str, default_year: str = "2026") -> set[str]:
    """MM-DD when year matches default_year (or is omitted); keeps YYYY-MM-DD for wrong years."""
    text = _CITATION.sub(" ", text)
    found: set[str] = set()
    for m in _ISO_DATE.finditer(text):
        yr, mo, dy = m.group(1), m.group(2), m.group(3)
        found.add(f"{mo}-{dy}" if yr == default_year else f"{yr}-{mo}-{dy}")
    remainder = _ISO_DATE.sub(" ", text)
    for m in _CN_FULL_DATE.finditer(remainder):
        yr, mo_i, dy_i = m.group(1), int(m.group(2)), int(m.group(3))
        md = f"{mo_i:02d}-{dy_i:02d}"
        found.add(md if yr == default_year else f"{yr}-{md}")
    remainder = _CN_FULL_DATE.sub(" ", remainder)
    for m in _CN_DATE.finditer(remainder):
        found.add(f"{int(m.group(1)):02d}-{int(m.group(2)):02d}")
    for m in _MD_DATE.finditer(remainder):
        month, day = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            found.add(f"{month:02d}-{day:02d}")
    return found


def _blank_dates(text: str) -> str:
    return _MD_DATE.sub(
        " ", _CN_DATE.sub(" ", _CN_FULL_DATE.sub(" ", _ISO_DATE.sub(" ", text)))
    )


def extract_claims(text: str) -> list[Claim]:
    """Percentages, unit values and bare decimals in an answer. Unitless integers are not claims."""
    cleaned = _blank_dates(strip_markup(text))
    taken: list[tuple[int, int]] = []
    claims: list[Claim] = []

    def free(span: tuple[int, int]) -> bool:
        return all(span[1] <= a or span[0] >= b for a, b in taken)

    def add(m: re.Match[str], kind: str, factor: float = 1.0) -> None:
        if not free(m.span()):
            return
        taken.append(m.span())
        value, decimals = _to_number(m.group(1))
        claims.append(Claim(m.group(0), kind, value, decimals, factor, m.start()))

    for m in _POINTS.finditer(cleaned):
        add(m, "points")
    for m in _PERCENT.finditer(cleaned):
        add(m, "percent")
    for m in _UNIT.finditer(cleaned):
        unit = m.group(2)
        add(m, "time" if unit in _TIME_FACTORS else "count", _TIME_FACTORS.get(unit, 1.0))
    for m in _RATIO.finditer(cleaned):
        add(m, "ratio")
    return sorted(claims, key=lambda c: c.start)


def conclusion_text(text: str) -> str:
    found = _CONCLUSION.search(text)
    return found.group(1) if found else ""


def numbers_in(text: str) -> set[str]:
    """Raw numeric tokens, used to drop claims that merely repeat the user's own words."""
    cleaned = _blank_dates(strip_markup(text))
    return {m.group(1).replace(",", "") for m in _BARE.finditer(cleaned)}


def _walk(node: Any, leaves: list[float], objects: list[list[float]]) -> None:
    if isinstance(node, bool):
        return
    if isinstance(node, (int, float)):
        leaves.append(float(node))
    elif isinstance(node, dict):
        own = [
            float(v)
            for v in node.values()
            if isinstance(v, (int, float)) and not isinstance(v, bool)
        ]
        objects.append(own)
        for v in node.values():
            _walk(v, leaves, objects)
    elif isinstance(node, list):
        own = [float(v) for v in node if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if own:
            objects.append(own)
        else:
            leaves.append(float(len(node)))
        for v in node:
            _walk(v, leaves, objects)


def build_candidates(tool_texts: list[str]) -> list[float]:
    """Sorted support set: every number a tool returned, x100, same-row differences and ratios.

    Ratios widen the set slightly (a made-up '2 倍' can find an accidental partner); the
    trade-off is accepted so that honest 'rose 7.5x' statements are not flagged.
    """
    values: set[float] = set()
    rates: dict[float, None] = {}
    for text in tool_texts:
        try:
            node = json.loads(text)
        except json.JSONDecodeError:
            continue
        leaves: list[float] = []
        objects: list[list[float]] = []
        _walk(node, leaves, objects)
        for v in leaves:
            # Answers state magnitudes ("z=-0.63" is read as 0.63), so signs are dropped.
            values.update((abs(v), abs(v) * 100))
            if 0 < abs(v) <= 1:
                rates[abs(v)] = None
        for own in objects:
            for a, b in itertools.combinations(own[:MAX_PAIR_NUMBERS], 2):
                diff = abs(a - b)
                values.update((diff, diff * 100))
                if a and b:
                    ratio = abs(a / b)
                    values.update((ratio, 1 / ratio, ratio * 100, 100 / ratio))
    # "X 与 Y 相差 N 个百分点" compares rates taken from different tool results.
    for a, b in itertools.combinations(list(rates)[:MAX_CROSS_RATES], 2):
        values.add(abs(a - b) * 100)
    return sorted(values)


def _near(sorted_values: list[float], target: float, abs_tol: float) -> bool:
    tol = max(0.01 * abs(target), abs_tol)
    i = bisect.bisect_left(sorted_values, target - tol)
    return i < len(sorted_values) and sorted_values[i] <= target + tol


def claim_supported(claim: Claim, candidates: list[float]) -> bool:
    return any(_near(candidates, value, tol) for value, tol in claim.readings())


def golden_variants(value: float, unit: str | None = None) -> list[float]:
    """Allowed numeric representations of a golden fact given its semantic unit."""
    if unit in ("count", "amount"):
        return [value]
    if unit == "ratio":
        variants = [value, value * 100]
        if 1.0 < value <= 10.0:
            variants.append((value - 1.0) * 100)
        return variants
    if unit == "duration_ms":
        return [value]
    if 0 < abs(value) <= 1.0:
        return [value, value * 100]
    return [value]


def answer_has_number(
    text: str, golden: float, rel_tolerance: float | None, unit: str | None = None
) -> bool:
    rel = rel_tolerance or 0.0
    if unit == "duration_ms":
        for claim in extract_claims(text):
            if claim.kind != "time":
                continue
            in_ms = claim.value * claim.unit_factor
            tol_ms = 0.5 * 10 ** (-claim.decimals) * claim.unit_factor
            if abs(in_ms - golden) <= max(rel * abs(golden), tol_ms):
                return True
    cleaned = _blank_dates(strip_markup(text))
    variants = golden_variants(golden, unit)
    for m in _BARE.finditer(cleaned):
        token, decimals = _to_number(m.group(1))
        if token == 0 and golden != 0:
            continue
        for variant in variants:
            if abs(token - variant) <= max(rel * abs(variant), 0.5 * 10 ** (-decimals)):
                return True
    return False
