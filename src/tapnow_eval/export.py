"""Score persistence, analysis files and casefile rendering.

Scores are saved so later analysis never calls a Judge again.
"""

from __future__ import annotations

import csv
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from tapnow_eval.aggregate import JudgeOutputs, TrialScore
from tapnow_eval.scorers.common import DimScore
from tapnow_eval.scorers.completion import JudgeBResult
from tapnow_eval.scorers.grounded import JudgeAResult
from tapnow_eval.scorers.satisfaction import JudgeCResult

# Excel on Windows misreads a UTF-8 CSV without a BOM when the cells are Chinese.
_CSV_ENCODING = "utf-8-sig"

# The model-facing tool envelope is up to 4000 characters; a casefile is for a person.
_CASEFILE_RESULT_CHARS = 1200

LEADING_COLUMNS = (
    "trace_id",
    "case_id",
    "trial",
    "split",
    "category",
    "clarity",
    "multi_turn",
    "input",
    "status",
    "D1",
    "D2",
    "D3",
    "D4",
    "S_w",
    "S_final",
    "passed",
    "gates",
    "primary_class",
    "labels",
    "judge_errors",
)

_DIM_ORDER = ("D1", "D2", "D3", "D4")


def json_ready(value: Any) -> Any:
    """Strict JSON: NaN becomes null, numpy scalars and DataFrames become plain Python."""
    if isinstance(value, dict):
        return {str(key): json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_ready(item) for item in value]
    if isinstance(value, pd.DataFrame):
        return json_ready(value.to_dict(orient="records"))
    if isinstance(value, np.ndarray):
        return json_ready(value.tolist())
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, np.floating):
        number = float(value)
        return None if math.isnan(number) else number
    if isinstance(value, float):
        return None if math.isnan(value) else value
    if value is pd.NA or value is pd.NaT:
        return None
    return value


def write_json(payload: Any, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(json_ready(payload), ensure_ascii=False, indent=2)
    path.write_text(text + "\n", encoding="utf-8")


def save_scores(scores: Sequence[TrialScore], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = [_dump_score(score) for score in scores]
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    path.write_text(text + "\n", encoding="utf-8")


def load_scores(path: Path) -> list[TrialScore]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError(f"{path} does not contain a score list")
    return [_load_score(item) for item in payload]


DELIVERABLE_COLUMNS = (
    "trace_id",
    "run_version",
    "case_id",
    "trial",
    "split",
    "category",
    "clarity",
    "multi_turn",
    "input",
    "status",
    "D1",
    "D2",
    "D3",
    "D4",
    "S_w",
    "S_final",
    "passed",
    "gates",
    "primary_class",
    "评分理由文本",
    "D1_reason",
    "D2_reason",
    "D3_reason",
    "D4_reason",
    "simulated_next_utterance",
    "tool_calls",
    "tool_budget",
    "latency_ms",
    "input_tokens",
    "output_tokens",
)


def _synthesize_reason_text(score: TrialScore) -> str:
    verdict = "通过" if score.passed else "未通过"
    gate_str = f"，触发门禁={','.join(score.gates)}" if score.gates else ""
    cls_str = f"，主故障={score.primary_class}" if score.primary_class else ""
    head = f"[{verdict}] S_w={score.s_w} -> S_final={score.s_final}{gate_str}{cls_str}"

    d1 = score.dims.get("D1")
    d2 = score.dims.get("D2")
    d3 = score.dims.get("D3")
    d4 = score.dims.get("D4")

    d2_extra = ""
    if score.judges.a and score.judges.a.claims:
        first_claim = score.judges.a.claims[0]
        d2_extra = (
            f"（JudgeA[{first_claim.severity}/{first_claim.type}]: {first_claim.reason}）"
        )

    d3_extra = ""
    if score.judges.b:
        behaviors = ",".join(f"T{t.turn}:{t.behavior}" for t in score.judges.b.turns)
        if behaviors:
            d3_extra = f"（行为={behaviors}）"

    parts = [
        head,
        f"[D1={d1.score if d1 else ''}] {d1.reason if d1 else ''}",
        f"[D2={d2.score if d2 else ''}] {d2.reason if d2 else ''}{d2_extra}",
        f"[D3={d3.score if d3 else ''}] {d3.reason if d3 else ''}{d3_extra}",
        f"[D4={d4.score if d4 else ''}] {d4.reason if d4 else ''}",
    ]
    return " ｜ ".join(parts)


def write_deliverable_csv(
    runs: Sequence[tuple[str, Sequence[TrialScore], Mapping[str, dict[str, Any]]]],
    path: Path,
) -> int:
    """Export submission-ready `评估结果表.csv` with synthesized Chinese reason column."""
    rows: list[dict[str, Any]] = []
    for run_version, scores, records_by_trace_id in runs:
        for score in scores:
            base = score.to_row()
            record = records_by_trace_id.get(score.trace_id) or {}
            next_utt = (
                score.judges.c.next_user_utterance
                if score.judges.c is not None
                else ""
            )
            rows.append(
                {
                    **base,
                    "run_version": run_version,
                    "input": _user_inputs(record),
                    "评分理由文本": _synthesize_reason_text(score),
                    "simulated_next_utterance": next_utt,
                }
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding=_CSV_ENCODING, newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=list(DELIVERABLE_COLUMNS), extrasaction="ignore"
        )
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _csv_cell(row.get(key)) for key in DELIVERABLE_COLUMNS})
    return len(rows)


def write_scores_csv(
    scores: Sequence[TrialScore],
    records_by_trace_id: Mapping[str, dict[str, Any]],
    path: Path,
) -> None:
    rows: list[dict[str, Any]] = []
    for score in scores:
        row = score.to_row()
        record = records_by_trace_id.get(score.trace_id) or {}
        row["input"] = _user_inputs(record)
        rows.append(row)
    extras = sorted({key for row in rows for key in row} - set(LEADING_COLUMNS))
    columns = [*LEADING_COLUMNS, *extras]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding=_CSV_ENCODING, newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _csv_cell(row.get(key)) for key in columns})


def write_analysis(result: dict[str, Any], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    result["case_table"].to_csv(out_dir / "case_table.csv", index=False, encoding="utf-8")
    result["slices"].to_csv(out_dir / "slices.csv", index=False, encoding="utf-8")
    result["eta_squared"].to_csv(out_dir / "eta_squared.csv", index=False, encoding="utf-8")
    breakdown = result["failure_breakdown"]
    if isinstance(breakdown, pd.DataFrame) and not breakdown.empty:
        breakdown.to_csv(out_dir / "failure_breakdown.csv", index=True, encoding="utf-8")
    write_json(result["hypotheses"], out_dir / "hypotheses.json")
    write_json(
        {
            "n_trials": result["n_trials"],
            "n_scored": result["n_scored"],
            "unscored_trace_ids": result["unscored_trace_ids"],
            "overlooked_by_gate": result["overlooked_by_gate"],
        },
        out_dir / "summary.json",
    )


def render_casefile(
    record: dict[str, Any],
    score: TrialScore | None = None,
    blind: bool = False,
) -> str:
    parts = [_header(record), _turns_section(record), _timeline(record)]
    if score is not None and not blind:
        parts.append(_scores(score))
    return "\n\n".join(part.strip("\n") for part in parts) + "\n"


def _dump_score(score: TrialScore) -> dict[str, Any]:
    return {
        "trace_id": score.trace_id,
        "case_id": score.case_id,
        "trial": score.trial,
        "split": score.split,
        "category": score.category,
        "clarity": score.clarity,
        "multi_turn": score.multi_turn,
        "status": score.status,
        "dims": {
            name: {"score": dim.score, "reason": dim.reason, "evidence": dim.evidence}
            for name, dim in score.dims.items()
        },
        "s_w": score.s_w,
        "s_final": score.s_final,
        "gates": list(score.gates),
        "passed": score.passed,
        "labels": list(score.labels),
        "primary_class": score.primary_class,
        "judge_errors": list(score.judge_errors),
        "flags": dict(score.flags),
        "metrics": dict(score.metrics),
        "judges": {
            "a": _dump_model(score.judges.a),
            "b": _dump_model(score.judges.b),
            "c": _dump_model(score.judges.c),
        },
    }


def _dump_model(
    model: JudgeAResult | JudgeBResult | JudgeCResult | None,
) -> dict[str, Any] | None:
    if model is None:
        return None
    return model.model_dump(mode="json")


def _load_score(raw: dict[str, Any]) -> TrialScore:
    return TrialScore(
        trace_id=raw["trace_id"],
        case_id=raw["case_id"],
        trial=raw["trial"],
        split=raw["split"],
        category=raw["category"],
        clarity=raw["clarity"],
        multi_turn=raw["multi_turn"],
        status=raw["status"],
        dims={name: _load_dim(item) for name, item in raw["dims"].items()},
        s_w=raw["s_w"],
        s_final=raw["s_final"],
        gates=list(raw["gates"]),
        passed=raw["passed"],
        labels=list(raw.get("labels") or []),
        primary_class=raw.get("primary_class"),
        judge_errors=list(raw.get("judge_errors") or []),
        flags=dict(raw.get("flags") or {}),
        metrics=dict(raw.get("metrics") or {}),
        judges=_load_judges(raw.get("judges") or {}),
    )


def _load_dim(raw: dict[str, Any]) -> DimScore:
    return DimScore(
        score=raw["score"],
        reason=raw["reason"],
        evidence=dict(raw.get("evidence") or {}),
    )


def _load_judges(raw: dict[str, Any]) -> JudgeOutputs:
    a = raw.get("a")
    b = raw.get("b")
    c = raw.get("c")
    return JudgeOutputs(
        a=None if a is None else JudgeAResult.model_validate(a),
        b=None if b is None else JudgeBResult.model_validate(b),
        c=None if c is None else JudgeCResult.model_validate(c),
    )


def _user_inputs(record: Mapping[str, Any]) -> str:
    parts: list[str] = []
    for turn in record.get("turns") or []:
        if isinstance(turn, dict):
            parts.append(str(turn.get("user_input") or ""))
        else:
            parts.append("")
    return " | ".join(parts)


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _prefix(value: Any, n: int = 12) -> str:
    if not isinstance(value, str):
        return ""
    return value[:n]


def _header(record: dict[str, Any]) -> str:
    cfg = record.get("run_config") or {}
    lines = [
        f"# {record.get('trace_id')}",
        "",
        f"- trace_id: {record.get('trace_id')}",
        f"- case_id: {record.get('case_id')}",
        f"- trial: {record.get('trial')}",
        f"- status: {record.get('status')}",
    ]
    error = record.get("error")
    if record.get("status") == "crashed" or error:
        if isinstance(error, dict):
            lines.append(f"- error: {error.get('type')}: {error.get('message')}")
        else:
            lines.append(f"- error: {error}")
    lines += [
        "",
        "## 运行配置",
        "",
        f"- model: {cfg.get('model')}",
        f"- temperature: {cfg.get('temperature')}",
        f"- seed: {cfg.get('seed')}",
        f"- prompt_version: {cfg.get('prompt_version')}",
        f"- prompt_sha256: {_prefix(cfg.get('prompt_sha256'))}",
        f"- tool_schema_version: {cfg.get('tool_schema_version')}",
        f"- code_version: {cfg.get('code_version')}",
        f"- data_fingerprint: {_prefix(cfg.get('data_fingerprint'))}",
    ]
    return "\n".join(lines)


def _turns_section(record: dict[str, Any]) -> str:
    lines = ["## 轮次", ""]
    for turn in record.get("turns") or []:
        metrics = turn.get("metrics") or {}
        metric_text = ", ".join(f"{key}={metrics[key]}" for key in sorted(metrics))
        output = turn.get("final_output") or ""
        lines += [
            f"### 第 {turn.get('turn_index')} 轮",
            "",
            f"- user_input: {turn.get('user_input') or ''}",
            f"- stop_reason: {turn.get('stop_reason')}",
            f"- metrics: {metric_text}",
            "- final_output:",
            "",
            "```",
            output if isinstance(output, str) else str(output),
            "```",
            "",
        ]
    return "\n".join(lines).rstrip()


def _timeline(record: dict[str, Any]) -> str:
    lines = ["## 时间线", ""]
    for span in _ordered_spans(record):
        lines.extend(_span_lines(span))
        lines.append("")
    return "\n".join(lines).rstrip()


def _ordered_spans(record: dict[str, Any]) -> list[dict[str, Any]]:
    spans = [span for span in (record.get("spans") or []) if isinstance(span, dict)]
    ordered = sorted(
        enumerate(spans),
        key=lambda item: (item[1].get("start_offset_ms") or 0, item[0]),
    )
    return [span for _, span in ordered]


def _span_lines(span: dict[str, Any]) -> list[str]:
    attrs = span.get("attributes") or {}
    kind = span.get("kind")
    lines = [
        f"### {span.get('span_id')} · {kind}",
        "",
        f"- span_id: {span.get('span_id')}",
        f"- kind: {kind}",
        f"- turn_index: {span.get('turn_index')}",
        f"- duration_ms: {span.get('duration_ms')}",
        f"- parent: {span.get('parent_span_id')}",
    ]
    if kind == "chat":
        lines.extend(_chat_lines(attrs))
    elif kind == "execute_tool":
        lines.extend(_tool_lines(attrs))
    elif kind == "guardrail":
        lines.extend(
            [
                f"- name: {attrs.get('tapnow.guardrail.name')}",
                f"- decision: {attrs.get('tapnow.guardrail.decision')}",
                f"- reason: {attrs.get('tapnow.guardrail.reason')}",
                *(
                    [f"- state_path: {attrs.get('tapnow.guardrail.state_path')}"]
                    if attrs.get("tapnow.guardrail.state_path")
                    else []
                ),
            ]
        )
    elif kind == "context_compaction":
        lines.extend(
            [
                f"- tokens_before: {attrs.get('tapnow.context.tokens_before')}",
                f"- tokens_after: {attrs.get('tapnow.context.tokens_after')}",
                f"- cleared_steps: {attrs.get('tapnow.context.cleared_steps')}",
                f"- pruned_steps: {attrs.get('tapnow.context.pruned_steps')}",
                f"- pinned_steps: {attrs.get('tapnow.context.pinned_steps')}",
            ]
        )
    elif kind == "invoke_agent":
        lines.extend(
            [
                f"- user_input: {attrs.get('tapnow.user_input')}",
                f"- final_output: {attrs.get('tapnow.final_output')}",
                f"- stop_reason: {attrs.get('tapnow.stop_reason')}",
            ]
        )
    return lines


def _chat_lines(attrs: dict[str, Any]) -> list[str]:
    messages = attrs.get("gen_ai.input.messages")
    count = len(messages) if isinstance(messages, list) else 0
    text, calls = _assistant_parts(attrs)
    return [
        f"- model: {attrs.get('gen_ai.request.model')}",
        (
            f"- tokens: input={attrs.get('gen_ai.usage.input_tokens')}"
            f", output={attrs.get('gen_ai.usage.output_tokens')}"
        ),
        f"- finish_reason: {attrs.get('gen_ai.response.finish_reasons')}",
        f"- forced_finalize: {attrs.get('tapnow.forced_finalize')}",
        f"- input_messages: {count}",
        f"- tool_calls: {'; '.join(calls)}",
        "- text:",
        "",
        "```",
        text,
        "```",
    ]


def _assistant_parts(attrs: dict[str, Any]) -> tuple[str, list[str]]:
    messages = attrs.get("gen_ai.output.messages")
    if not isinstance(messages, list) or not messages or not isinstance(messages[0], dict):
        return "", []
    message = messages[0]
    text = message.get("content") or ""
    if not isinstance(text, str):
        text = str(text)
    calls: list[str] = []
    for tool_call in message.get("tool_calls") or []:
        if not isinstance(tool_call, dict):
            continue
        function = tool_call.get("function") or {}
        if not isinstance(function, dict):
            continue
        calls.append(f"{function.get('name')}({function.get('arguments')})")
    return text, calls


def _tool_lines(attrs: dict[str, Any]) -> list[str]:
    sql = attrs.get("tapnow.tool.executed_sql")
    if isinstance(sql, list):
        sql_text = " | ".join(str(item) for item in sql)
    elif sql is None:
        sql_text = ""
    else:
        sql_text = str(sql)
    result = attrs.get("gen_ai.tool.call.result") or ""
    if not isinstance(result, str):
        result = json.dumps(result, ensure_ascii=False)
    body, marker = _clip(result)
    lines = [
        f"- step_id: {attrs.get('tapnow.step_id')}",
        f"- tool: {attrs.get('gen_ai.tool.name')}",
        f"- arguments: {attrs.get('gen_ai.tool.call.arguments')}",
        f"- ok: {attrs.get('tapnow.tool.ok')}",
        f"- error.type: {attrs.get('error.type')}",
        f"- cache_hit: {attrs.get('tapnow.tool.cache_hit')}",
        f"- row_count: {attrs.get('tapnow.tool.row_count')}",
        f"- executed_sql: {sql_text}",
        "- result:",
        "",
        "```",
        body,
        "```",
    ]
    if marker:
        lines.append(marker)
    return lines


def _clip(text: str) -> tuple[str, str | None]:
    if len(text) <= _CASEFILE_RESULT_CHARS:
        return text, None
    return text[:_CASEFILE_RESULT_CHARS], f"(truncated, {len(text)} chars)"


def _scores(score: TrialScore) -> str:
    lines = [
        "## Scores",
        "",
        f"- S_w: {score.s_w}",
        f"- S_final: {score.s_final}",
        f"- passed: {score.passed}",
        f"- gates: {','.join(score.gates)}",
        f"- primary_class: {score.primary_class}",
        f"- labels: {','.join(score.labels)}",
        "",
    ]
    names = [name for name in _DIM_ORDER if name in score.dims]
    names += sorted(name for name in score.dims if name not in _DIM_ORDER)
    for name in names:
        dim = score.dims[name]
        lines += [f"### {name}", "", f"- score: {dim.score}", f"- reason: {dim.reason}", ""]
    lines.extend(_judge_a(score))
    lines.extend(_judge_b(score))
    lines.extend(_judge_c(score))
    return "\n".join(lines).rstrip()


def _judge_a(score: TrialScore) -> list[str]:
    lines = ["### Judge A", ""]
    judge = score.judges.a
    if judge is None or not judge.claims:
        lines += ["- claims: none", ""]
        return lines
    for claim in judge.claims:
        lines += [
            f"- quote: {claim.quote}",
            f"  type: {claim.type}",
            f"  severity: {claim.severity}",
            f"  reason: {claim.reason}",
        ]
    lines.append("")
    return lines


def _judge_b(score: TrialScore) -> list[str]:
    lines = ["### Judge B", ""]
    judge = score.judges.b
    if judge is None:
        lines += ["- behavior: none", ""]
        return lines
    for turn in judge.turns:
        lines.append(f"- turn {turn.turn}: behavior={turn.behavior}; evidence={turn.evidence}")
    lines.append("")
    return lines


def _judge_c(score: TrialScore) -> list[str]:
    lines = ["### Judge C", ""]
    judge = score.judges.c
    if judge is None:
        lines.append("- reaction: none")
    else:
        lines += [
            f"- reaction: {judge.reaction}",
            f"- reason: {judge.reason}",
            f"- next_user_utterance: {judge.next_user_utterance}",
        ]
    lines.append("")
    return lines
