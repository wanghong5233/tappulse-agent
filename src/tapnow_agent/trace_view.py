"""OTel-style 3-level progressive disclosure trace inspector for TapPulse CLI.

Levels:
  - L1 (`/trace`): full-session chronological span waterfall across all turns (untruncated SQL).
  - L2 (`/trace S3`): single-step span inspector (OTel metadata, full SQL/args, pretty payload).
  - L3 (`/trace 1` / `/trace full`): turn-scoped waterfall or full-session with result summaries.
"""

from __future__ import annotations

import json
import re
from typing import Any

_STEP_RE = re.compile(r"^S\d+$", re.IGNORECASE)
_DETAIL_PAYLOAD_LIMIT = 2800
_FULL_PREVIEW_LIMIT = 260


class _Style:
    def __init__(self, ansi: bool) -> None:
        self.ansi = ansi

    def wrap(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.ansi else text

    def dim(self, text: str) -> str:
        return self.wrap("2", text)

    def bold(self, text: str) -> str:
        return self.wrap("1", text)

    def cyan(self, text: str) -> str:
        return self.wrap("1;36", text)

    def green(self, text: str) -> str:
        return self.wrap("32", text)

    def yellow(self, text: str) -> str:
        return self.wrap("33", text)

    def red(self, text: str) -> str:
        return self.wrap("31", text)

    def info_cyan(self, text: str) -> str:
        return self.wrap("36", text)


def _fmt_ms(ms: int | float | None) -> str:
    val = int(ms or 0)
    return f"{val}ms" if val < 1000 else f"{val / 1000:.2f}s"


def _fmt_k(n: int | None) -> str:
    val = int(n or 0)
    return f"{val / 1000:.1f}k" if val >= 1000 else str(val)


def _clip(text: str, limit: int) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _parse_json(raw: Any) -> Any:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _extract_sql(attrs: dict[str, Any]) -> str | None:
    executed = attrs.get("tapnow.tool.executed_sql")
    if isinstance(executed, str) and executed.strip() and not executed.startswith("-- "):
        return " ".join(executed.split())
    parsed_args = _parse_json(attrs.get("gen_ai.tool.call.arguments"))
    if isinstance(parsed_args, dict) and isinstance(parsed_args.get("sql"), str):
        return " ".join(parsed_args["sql"].split())
    return None


def _chat_outcome(attrs: dict[str, Any]) -> str:
    err = attrs.get("error.type")
    if err:
        return f"! error({err})"
    out_msgs = attrs.get("gen_ai.output.messages") or []
    if out_msgs and isinstance(out_msgs[0], dict):
        tool_calls = out_msgs[0].get("tool_calls") or []
        if tool_calls:
            names: list[str] = []
            for tc in tool_calls:
                fn = (tc.get("function") or {}).get("name") if isinstance(tc, dict) else None
                if fn:
                    names.append(str(fn))
            if names:
                return "→ " + ", ".join(names)
    if attrs.get("tapnow.forced_finalize"):
        return "→ forced_finalize"
    return "→ final_answer"


def _short_date(d: Any) -> str:
    txt = str(d or "")
    return txt[5:] if len(txt) == 10 and txt[4] == "-" and txt[7] == "-" else txt


def _compact_tool_args(tname: str, attrs: dict[str, Any]) -> str:
    raw_args = str(attrs.get("gen_ai.tool.call.arguments") or "")
    parsed = _parse_json(raw_args)
    if not isinstance(parsed, dict) or not parsed:
        flat = " ".join(raw_args.split())
        return "" if not flat or flat == "{}" else _clip(flat, 120)

    def _fmt_filters(f: Any) -> str:
        if not isinstance(f, dict):
            return ""
        pairs = [f"{k}={v}" for k, v in f.items() if v is not None]
        return f" · where({', '.join(pairs)})" if pairs else ""

    if tname == "lookup_metric":
        return f'term="{parsed.get("term", "")}"'
    if tname == "metric_timeseries":
        m = parsed.get("metric", "")
        s0, s1 = _short_date(parsed.get("start_date")), _short_date(parsed.get("end_date"))
        return f"{m} · {s0}..{s1}{_fmt_filters(parsed.get('filters'))}"
    if tname == "compare_segments":
        m = parsed.get("metric", "")
        dim = parsed.get("dimension", "")
        t0, t1 = _short_date(parsed.get("target_start")), _short_date(parsed.get("target_end"))
        b0, b1 = _short_date(parsed.get("baseline_start")), _short_date(parsed.get("baseline_end"))
        return f"{m} by {dim} · {t0}..{t1} vs {b0}..{b1}{_fmt_filters(parsed.get('filters'))}"
    if tname == "profile_data_quality":
        s0, s1 = _short_date(parsed.get("start_date")), _short_date(parsed.get("end_date"))
        cols = parsed.get("columns")
        col_part = f" · cols={cols}" if cols else ""
        return f"{s0}..{s1}{col_part}" if (s0 or s1) else col_part.lstrip(" ·")
    return _clip(" ".join(raw_args.split()), 120)


def _tool_warning_detail(attrs: dict[str, Any]) -> str | None:
    payload = _parse_json(attrs.get("gen_ai.tool.call.result"))
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        warn = payload["data"].get("warning")
        if isinstance(warn, str) and warn.strip():
            return " ".join(warn.split())
    return None


def _tool_error_detail(attrs: dict[str, Any]) -> str | None:
    payload = _parse_json(attrs.get("gen_ai.tool.call.result"))
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        err = payload["error"]
        msg = str(err.get("message") or "").strip()
        hint = str(err.get("hint") or "").strip()
        if msg and hint:
            return f"{msg}（hint: {hint}）"
        return msg or hint or None
    return None


def _tool_result_preview(attrs: dict[str, Any]) -> str | None:
    payload = _parse_json(attrs.get("gen_ai.tool.call.result"))
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if data is None:
        return None
    compact = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if len(compact) <= _FULL_PREVIEW_LIMIT:
        return compact
    return f"{compact[:_FULL_PREVIEW_LIMIT]}… ({len(compact)} chars)"


def _render_header(
    record: dict[str, Any], s: _Style, trace_file: str | None
) -> list[str]:
    rc = record.get("run_config") or {}
    metrics = record.get("metrics") or {}
    spans = record.get("spans") or []

    tid = str(record.get("trace_id") or record.get("session_id") or "?")
    model = rc.get("model") or "?"
    pver = rc.get("prompt_version") or "?"
    cver = rc.get("code_version") or "?"
    dfp = str(rc.get("data_fingerprint") or "")[:8]

    guardrails = sum(1 for sp in spans if sp.get("kind") == "guardrail")
    tool_calls = int(metrics.get("tool_calls", 0))
    tool_errors = int(metrics.get("tool_errors", 0))
    cache_hits = int(metrics.get("cache_hits", 0))
    llm_calls = int(metrics.get("llm_calls") or sum(1 for sp in spans if sp.get("kind") == "chat"))
    in_tok = int(metrics.get("input_tokens", 0))
    out_tok = int(metrics.get("output_tokens", 0))
    latency = _fmt_ms(metrics.get("latency_ms", 0))
    turns_n = int(metrics.get("turns", len(record.get("turns") or [])))

    tool_extra: list[str] = []
    if tool_errors:
        tool_extra.append(f"{tool_errors} err")
    if cache_hits:
        tool_extra.append(f"{cache_hits} cache")
    tool_str = f"{tool_calls} ({', '.join(tool_extra)})" if tool_extra else str(tool_calls)

    meta_parts = [f"id={tid}", f"model={model}", f"prompt={pver}", f"code={cver}"]
    if dfp:
        meta_parts.append(f"db={dfp}")

    lines = [
        f"  {s.cyan('◆ Trace 瀑布视图')} {s.dim('· ' + ' · '.join(meta_parts))}",
        "  "
        + s.dim(
            f"汇总：turns={turns_n} · tool_calls={tool_str} · llm_calls={llm_calls}"
            f" · tokens={_fmt_k(in_tok)} in / {_fmt_k(out_tok)} out"
            f" · latency={latency} · guardrails={guardrails}"
        ),
    ]
    if trace_file:
        lines.append(f"  {s.dim(f'文件：{trace_file}')}")
    return lines


def _render_turn(
    turn: dict[str, Any],
    turn_spans: list[dict[str, Any]],
    s: _Style,
    *,
    full: bool,
) -> list[str]:
    t_idx = turn.get("turn_index", 1)
    user_q = _clip(str(turn.get("user_input") or ""), 84)
    stop = turn.get("stop_reason") or "?"
    t_metrics = turn.get("metrics") or {}
    t_dur = _fmt_ms(t_metrics.get("latency_ms", 0))

    lines = [
        "",
        f"  {s.bold(f'Turn #{t_idx}')} {s.dim('·')} \"{user_q}\" "
        f"{s.dim(f'· {t_dur} · stop={stop}')}",
    ]

    ordered = [
        sp
        for _, sp in sorted(
            enumerate(turn_spans),
            key=lambda item: (int(item[1].get("start_offset_ms") or 0), item[0]),
        )
        if sp.get("kind") != "invoke_agent"
    ]
    tool_count = sum(1 for sp in ordered if sp.get("kind") == "execute_tool")

    entries: list[list[str]] = []
    for sp in ordered:
        kind = sp.get("kind")
        attrs = sp.get("attributes") or {}
        dur = _fmt_ms(sp.get("duration_ms", 0))

        if kind == "chat":
            in_t = int(attrs.get("gen_ai.usage.input_tokens") or 0)
            out_t = int(attrs.get("gen_ai.usage.output_tokens") or 0)
            outcome = _chat_outcome(attrs)
            tok_part = f"{in_t:,} in / {out_t:,} out" if (in_t or out_t) else "no-usage"
            entries.append(
                [
                    f"{s.dim('○')} {s.dim('chat')} {s.dim(f'· {dur} · {tok_part}')} {outcome}"
                ]
            )
            continue

        if kind == "execute_tool":
            sid = str(attrs.get("tapnow.step_id") or "?")
            tname = str(attrs.get("gen_ai.tool.name") or "?")
            ok = bool(attrs.get("tapnow.tool.ok", True))
            cache = bool(attrs.get("tapnow.tool.cache_hit", False))
            rows = int(attrs.get("tapnow.tool.row_count") or 0)
            truncated = bool(attrs.get("tapnow.tool.truncated", False))

            if cache:
                icon, status = s.info_cyan("↺"), s.info_cyan("cache")
            elif ok:
                icon, status = s.green("✓"), s.green("ok")
            else:
                etype = attrs.get("error.type") or "error"
                icon, status = s.yellow("!"), s.yellow(f"error({etype})")

            trunc_tag = " · truncated" if truncated else ""
            sub_lines: list[str] = []

            sql = _extract_sql(attrs) if tname == "run_sql" else None
            inline_args = ""
            if tname != "run_sql":
                compact_args = _compact_tool_args(tname, attrs)
                if compact_args:
                    inline_args = f"  {s.dim(compact_args)}"

            head = (
                f"{icon} {s.bold(f'[{sid}]')} {tname} "
                f"{s.dim('·')} {status} {s.dim(f'· rows={rows}{trunc_tag} · {dur}')}{inline_args}"
            )
            sub_lines.append(head)

            if sql:
                sub_lines.append(f"   {s.info_cyan('SQL:')} {sql}")

            if not ok:
                err_txt = _tool_error_detail(attrs)
                if err_txt:
                    sub_lines.append(f"   {s.yellow('err:')} {err_txt}")
            else:
                warn_txt = _tool_warning_detail(attrs)
                if warn_txt:
                    sub_lines.append(f"   {s.yellow('warn:')} {warn_txt}")
                if full:
                    preview = _tool_result_preview(attrs)
                    if preview:
                        sub_lines.append(f"   {s.dim('out:')} {s.dim(preview)}")

            entries.append(sub_lines)
            continue

        if kind == "guardrail":
            gname = attrs.get("tapnow.guardrail.name") or "guard"
            decision = attrs.get("tapnow.guardrail.decision") or "warn"
            reason = attrs.get("tapnow.guardrail.reason") or ""
            path = attrs.get("tapnow.guardrail.state_path")
            path_part = f" · path={'→'.join(path)}" if isinstance(path, list) and path else ""
            entries.append(
                [
                    f"{s.yellow('!')} {s.yellow(f'[guardrail:{gname}]')} "
                    f"{decision} {s.dim(f'· {reason}{path_part}')}"
                ]
            )
            continue

        if kind == "context_compaction":
            before = attrs.get("tapnow.context.tokens_before", 0)
            after = attrs.get("tapnow.context.tokens_after", 0)
            cleared = attrs.get("tapnow.context.cleared_steps") or []
            entries.append(
                [
                    f"{s.dim('≡ [compaction]')} "
                    f"{s.dim(f'tokens {before} → {after} · cleared={len(cleared)}')}"
                ]
            )

    if tool_count == 0:
        entries.append(
            [s.yellow("! 诊断提示：本轮 tool_calls=0（未调用任何只读工具即直接作答）")]
        )

    for idx, block in enumerate(entries):
        is_last = idx == len(entries) - 1
        branch = "└─" if is_last else "├─"
        rail = "  " if is_last else "│ "
        lines.append(f"  {s.dim(branch)} {block[0]}")
        for extra in block[1:]:
            lines.append(f"  {s.dim(rail)} {extra}")

    return lines


def _render_step_detail(
    record: dict[str, Any], step_id: str, s: _Style, trace_file: str | None
) -> str:
    target = step_id.upper()
    spans = record.get("spans") or []
    match: dict[str, Any] | None = None
    available: list[str] = []
    for sp in spans:
        if sp.get("kind") != "execute_tool":
            continue
        sid = str((sp.get("attributes") or {}).get("tapnow.step_id") or "")
        if sid:
            available.append(sid)
        if sid.upper() == target:
            match = sp

    if match is None:
        avail_str = ", ".join(available) if available else "无"
        return f"  未找到步骤 {target}（当前会话可用步骤：{avail_str}）。"

    attrs = match.get("attributes") or {}
    tname = str(attrs.get("gen_ai.tool.name") or "?")
    ok = bool(attrs.get("tapnow.tool.ok", True))
    cache = bool(attrs.get("tapnow.tool.cache_hit", False))
    rows = int(attrs.get("tapnow.tool.row_count") or 0)
    truncated = bool(attrs.get("tapnow.tool.truncated", False))
    pinned = bool(attrs.get("tapnow.tool.pinned", False))
    status = "cache" if cache else ("ok" if ok else f"error({attrs.get('error.type') or 'error'})")

    span_id = match.get("span_id")
    parent_id = match.get("parent_span_id")
    turn_idx = match.get("turn_index")
    offset_s = _fmt_ms(match.get("start_offset_ms"))
    dur_s = _fmt_ms(match.get("duration_ms"))
    lines = [
        f"  {s.cyan(f'◆ Span 详情 · [{target}] {tname}')} "
        f"{s.dim(f'· span={span_id} · parent={parent_id}')}",
        "  "
        + s.dim(
            f"元数据：turn=#{turn_idx} · offset=+{offset_s}"
            f" · duration={dur_s} · status={status}"
            f" · rows={rows} · truncated={truncated} · pinned={pinned}"
        ),
    ]
    if trace_file:
        lines.append(f"  {s.dim(f'文件：{trace_file}')}")

    sql = _extract_sql(attrs)
    if sql:
        lines.append(f"\n  {s.bold('SQL')}")
        lines.append(f"  {sql}")

    raw_args = attrs.get("gen_ai.tool.call.arguments")
    parsed_args = _parse_json(raw_args)
    lines.append(f"\n  {s.bold('入参 (arguments)')}")
    if parsed_args is not None:
        for ln in json.dumps(parsed_args, ensure_ascii=False, indent=2).splitlines():
            lines.append(f"  {ln}")
    else:
        lines.append(f"  {raw_args or '{}'}")

    raw_res = attrs.get("gen_ai.tool.call.result")
    parsed_res = _parse_json(raw_res)
    lines.append(f"\n  {s.bold('返回载荷 (result)')}")
    if parsed_res is not None:
        pretty = json.dumps(parsed_res, ensure_ascii=False, indent=2)
    else:
        pretty = str(raw_res or "(empty)")

    if len(pretty) > _DETAIL_PAYLOAD_LIMIT:
        shown = pretty[:_DETAIL_PAYLOAD_LIMIT]
        rem = len(pretty) - _DETAIL_PAYLOAD_LIMIT
        pretty = f"{shown}\n... (已省略后续 {rem:,} 字符；完整载荷见 sessions.jsonl)"
    for ln in pretty.splitlines():
        lines.append(f"  {ln}")

    return "\n".join(lines)


def _sample_step_id(record: dict[str, Any]) -> str | None:
    spans = record.get("spans") or []
    sql_step: str | None = None
    any_step: str | None = None
    for sp in spans:
        if sp.get("kind") != "execute_tool":
            continue
        attrs = sp.get("attributes") or {}
        sid = attrs.get("tapnow.step_id")
        if not sid:
            continue
        any_step = str(sid)
        if attrs.get("gen_ai.tool.name") == "run_sql":
            sql_step = str(sid)
    return sql_step or any_step


def render_trace(
    record: dict[str, Any],
    arg: str = "",
    *,
    ansi: bool = True,
    trace_file: str | None = None,
) -> str:
    """Render an OTel-structured session record at L1 (waterfall), L2 (step), or L3 (turn/full)."""
    turns = record.get("turns") or []
    if not turns:
        return "  当前会话尚无已完成的诊断轨迹。"

    s = _Style(ansi)
    token = arg.strip()

    if _STEP_RE.match(token):
        return _render_step_detail(record, token, s, trace_file)

    full = False
    turn_filter: int | None = None
    if token in ("full", "-v", "--full"):
        full = True
    elif token.isdigit():
        turn_filter = int(token)
    elif token:
        return (
            "  用法：/trace（全会话瀑布） | /trace S3（单步详情）"
            " | /trace 1（指定轮次） | /trace full（展开返回）"
        )

    spans = record.get("spans") or []
    by_turn: dict[int, list[dict[str, Any]]] = {}
    for sp in spans:
        t_idx = int(sp.get("turn_index") or 1)
        by_turn.setdefault(t_idx, []).append(sp)

    selected_turns = (
        [t for t in turns if int(t.get("turn_index") or 0) == turn_filter]
        if turn_filter is not None
        else turns
    )
    if not selected_turns:
        return f"  当前会话仅有 {len(turns)} 轮，未找到 Turn #{turn_filter}。"

    lines = _render_header(record, s, trace_file)
    for t in selected_turns:
        t_idx = int(t.get("turn_index") or 1)
        lines.extend(_render_turn(t, by_turn.get(t_idx, []), s, full=full))

    sample_sid = _sample_step_id(record)
    hints: list[str] = []
    if sample_sid:
        hints.append(f"/trace {sample_sid} 查看单步完整返回")
    if len(turns) > 1 and turn_filter is None:
        hints.append("/trace 1 只看单轮")
    if not full:
        hints.append("/trace full 展开返回摘要")
    if hints:
        lines.append("")
        lines.append(f"  {s.dim('下钻：' + ' · '.join(hints))}")

    return "\n".join(lines)
