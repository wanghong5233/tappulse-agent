"""Command-line entry: interactive chat, single question, or report export."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, TextIO

from tapnow_agent.config import DEFAULT_DB_PATH, PROJECT_ROOT, load_settings
from tapnow_agent.llm import ChatClient, OpenAIChat
from tapnow_agent.loop import Agent, TurnResult
from tapnow_agent.prompts import DEFAULT_PROMPT_VERSION, load_system_prompt
from tapnow_agent.report import build_report, summarize_report_charts
from tapnow_agent.state import Step
from tapnow_agent.tools.catalog import build_registry
from tapnow_agent.tools.registry import Registry
from tapnow_agent.trace import write_manifest
from tapnow_agent.trace_view import render_trace

DEFAULT_TRACE_DIR = PROJECT_ROOT / "traces" / "adhoc"
_ARGS_PREVIEW = 92
_SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
_MD_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$", re.MULTILINE)
_MD_BOLD_RE = re.compile(r"\*\*([^*\n]+)\*\*")
_MD_CODE_RE = re.compile(r"`([^`\n]+)`")
_MD_CITE_RE = re.compile(r"(\[S\d+\])")
_MD_TABLE_SEP_RE = re.compile(r"^(\s*\|[\s:\-\|]+\|\s*)$", re.MULTILINE)


def _supports_ansi(stream: TextIO) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("TAPNOW_FORCE_STYLE") == "1":
        return True
    is_tty = getattr(stream, "isatty", None)
    return bool(callable(is_tty) and is_tty())


def _enable_windows_console() -> None:
    if sys.platform != "win32":
        return
    if _supports_ansi(sys.stdout) or _supports_ansi(sys.stderr):
        os.system("")


def _render_markdown_tty(text: str, ansi: bool) -> str:
    if not ansi:
        return text
    styled = _MD_TABLE_SEP_RE.sub(r"\033[2m\1\033[0m", text)
    styled = _MD_HEADING_RE.sub(r"\033[1;36m\2\033[0m", styled)
    styled = _MD_BOLD_RE.sub(r"\033[1;97m\1\033[0m", styled)
    styled = _MD_CODE_RE.sub(r"\033[33m\1\033[0m", styled)
    styled = _MD_CITE_RE.sub(r"\033[36m\1\033[0m", styled)
    return styled


def _short_date(val: Any) -> str:
    s = str(val or "")
    return s[5:] if len(s) == 10 and s[4] == "-" and s[7] == "-" else s


def _fmt_k(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def _format_step_args(step: Step) -> tuple[str, str | None]:
    """Return (inline_summary, optional_sql_subline) without cutting key params mid-word."""
    try:
        parsed = json.loads(step.arguments) if step.arguments else {}
    except json.JSONDecodeError:
        parsed = None

    if step.tool == "run_sql":
        sql: str | None = None
        if step.executed_sql:
            first = step.executed_sql[0]
            if isinstance(first, str) and not first.startswith("-- "):
                sql = " ".join(first.split())
        if sql is None and isinstance(parsed, dict) and isinstance(parsed.get("sql"), str):
            sql = " ".join(parsed["sql"].split())
        return "", sql

    if not isinstance(parsed, dict) or not parsed:
        flat = " ".join(step.arguments.split())
        return ("" if not flat or flat == "{}" else flat[:_ARGS_PREVIEW]), None

    def _flt(raw: Any) -> str:
        if not isinstance(raw, dict):
            return ""
        parts = [f"{k}={v}" for k, v in raw.items() if v is not None]
        return f" · where({', '.join(parts)})" if parts else ""

    if step.tool == "lookup_metric":
        return f'term="{parsed.get("term", "")}"', None
    if step.tool == "metric_timeseries":
        m = parsed.get("metric", "")
        s0, s1 = _short_date(parsed.get("start_date")), _short_date(parsed.get("end_date"))
        return f"{m} · {s0}..{s1}{_flt(parsed.get('filters'))}", None
    if step.tool == "compare_segments":
        m = parsed.get("metric", "")
        dim = parsed.get("dimension", "")
        t0, t1 = _short_date(parsed.get("target_start")), _short_date(parsed.get("target_end"))
        b0, b1 = _short_date(parsed.get("baseline_start")), _short_date(parsed.get("baseline_end"))
        return f"{m} by {dim} · {t0}..{t1} vs {b0}..{b1}{_flt(parsed.get('filters'))}", None
    if step.tool == "profile_data_quality":
        s0, s1 = _short_date(parsed.get("start_date")), _short_date(parsed.get("end_date"))
        cols = parsed.get("columns")
        c_part = f" · cols={cols}" if cols else ""
        return (f"{s0}..{s1}{c_part}" if (s0 or s1) else c_part.lstrip(" ·")), None
    return " ".join(step.arguments.split())[:_ARGS_PREVIEW], None


def _format_step_insight(step: Step) -> tuple[str | None, str | None]:
    """Return (short_metric_insight, warning_text) from full_data if present."""
    data = step.full_data
    if not step.ok or not isinstance(data, dict):
        return None, None
    warn = data.get("warning")
    warn_txt = " ".join(warn.split()) if isinstance(warn, str) and warn.strip() else None

    if step.tool == "lookup_metric":
        matches = data.get("matches") or []
        keys = [str(m.get("metric_key")) for m in matches[:2] if isinstance(m, dict)]
        return (f"→ {', '.join(keys)}" if keys else None), warn_txt
    if step.tool == "metric_timeseries":
        is_ratio = data.get("value_type") == "ratio" or str(data.get("metric", "")).endswith(
            "_rate"
        )
        base = data.get("baseline") or {}
        med = base.get("median")
        anoms = data.get("anomalous_dates") or []
        parts: list[str] = []
        if med is not None:
            parts.append(f"基线 {med * 100:.2f}%" if is_ratio else f"基线 {med:.2f}")
        parts.append(f"异常日 {len(anoms)}天")
        return " · ".join(parts), warn_txt
    if step.tool == "compare_segments":
        is_ratio = data.get("value_type") == "ratio" or str(data.get("metric", "")).endswith(
            "_rate"
        )
        tot = data.get("total") or {}
        chg = tot.get("change")
        segs = data.get("segments") or []
        parts = []
        if chg is not None:
            parts.append(f"Δ={chg * 100:+.2f}pp" if is_ratio else f"Δ={chg:+.2f}")
        if segs and isinstance(segs[0], dict):
            top_v = segs[0].get("value")
            top_c = segs[0].get("contribution")
            if top_c is not None:
                c_txt = f"{top_c * 100:+.2f}pp" if is_ratio else f"{top_c:+.2f}"
                parts.append(f"top={top_v}({c_txt})")
        return (" · ".join(parts) if parts else None), warn_txt
    if step.tool == "profile_data_quality":
        tot_r = data.get("total_rows")
        dist = data.get("distinct_task_ids")
        dup = data.get("duplicate_rows")
        if dup is None and isinstance(tot_r, int) and isinstance(dist, int):
            dup = tot_r - dist
        if tot_r is not None and dup is not None:
            return f"rows={tot_r:,} · dup={dup:,}", warn_txt
    if step.tool == "get_schema":
        tables = data.get("tables") or {}
        if data.get("source_mode") == "external_custom":
            names = ", ".join(list(tables.keys())[:3])
            return f"external({names})", warn_txt
        return f"{len(tables)}表 · as_of={data.get('as_of_date', '')}", warn_txt
    return None, warn_txt


def _guardrail_action_hint(name: str) -> str:
    if name == "unbacked_citation":
        return "拦截无依据草稿，强制重调只读工具"
    if name in ("sql_readonly", "permission_policy"):
        return "权限状态机阻断写操作（只读红线）"
    if name == "repeat_call":
        return "命中重复调用缓存，阻断无效循环"
    return "触发运行预算/安全护栏，收敛作答"


class _TurnDisplay:
    """Restrained TTY progress & response framing (plain text fallback when piped)."""

    def __init__(self, out: TextIO | None = None, err: TextIO | None = None) -> None:
        self.out = out if out is not None else sys.stdout
        self.err = err if err is not None else sys.stderr
        self.out_ansi = _supports_ansi(self.out)
        self.err_ansi = _supports_ansi(self.err)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._active = False
        self._steps = 0
        self._guardrails = 0
        self._t0 = 0.0

    def _clear_spinner_locked(self) -> None:
        if self._active:
            self.err.write("\r\033[K")
            self.err.flush()

    def _spin_loop(self) -> None:
        idx = 0
        while not self._stop.wait(0.09):
            frame = _SPINNER_FRAMES[idx % len(_SPINNER_FRAMES)]
            idx += 1
            elapsed = time.monotonic() - self._t0
            with self._lock:
                if not self._active:
                    continue
                self.err.write(
                    f"\r\033[K  \033[36m{frame}\033[0m"
                    f" \033[2mTapPulse 正在推理与查证… ({elapsed:.1f}s)\033[0m"
                )
                self.err.flush()

    def start(self) -> None:
        self._steps = 0
        self._guardrails = 0
        self._t0 = time.monotonic()
        if not self.err_ansi:
            return
        self._stop.clear()
        self._active = True
        self._thread = threading.Thread(target=self._spin_loop, daemon=True)
        self._thread.start()

    def stop(self) -> float:
        elapsed = time.monotonic() - self._t0
        if self._thread is not None:
            self._stop.set()
            with self._lock:
                self._clear_spinner_locked()
                self._active = False
            self._thread.join(timeout=0.5)
            self._thread = None
        return elapsed

    def on_step(self, step: Step, duration_ms: int) -> None:
        self._steps += 1
        inline_args, sql_line = _format_step_args(step)
        insight, warn_txt = _format_step_insight(step)
        with self._lock:
            self._clear_spinner_locked()
            if self.err_ansi:
                if step.cache_hit:
                    icon, tag = "\033[36m↺\033[0m", "\033[36mcache\033[0m"
                elif step.ok:
                    icon, tag = "\033[32m✓\033[0m", "\033[32mok\033[0m"
                else:
                    etype = step.error_type or "error"
                    icon, tag = "\033[33m!\033[0m", f"\033[33merror({etype})\033[0m"
                arg_part = f"  \033[2m{inline_args}\033[0m" if inline_args else ""
                ins_part = f"  \033[36m{insight}\033[0m" if insight else ""
                line = (
                    f"  \033[2m├─\033[0m {icon} \033[1m[{step.step_id}]\033[0m {step.tool}"
                    f" \033[2m·\033[0m {tag}"
                    f" \033[2m· rows={step.row_count} · {duration_ms}ms\033[0m"
                    f"{arg_part}{ins_part}\n"
                )
                self.err.write(line)
                if sql_line:
                    self.err.write(f"  \033[2m│   \033[36mSQL:\033[0m \033[2m{sql_line}\033[0m\n")
                if warn_txt:
                    self.err.write(
                        f"  \033[2m│   \033[33m! warn:\033[0m \033[33m{warn_txt}\033[0m\n"
                    )
            else:
                if step.cache_hit:
                    flag = "cache"
                elif step.ok:
                    flag = "ok"
                else:
                    flag = f"error({step.error_type})" if step.error_type else "error"
                extra = f" {inline_args}" if inline_args else ""
                ins = f" [{insight}]" if insight else ""
                line = (
                    f"  ├─ [{step.step_id}] {step.tool} {flag} rows={step.row_count}"
                    f" ({duration_ms}ms){extra}{ins}\n"
                )
                self.err.write(line)
                if sql_line:
                    self.err.write(f"  │   SQL: {sql_line}\n")
                if warn_txt:
                    self.err.write(f"  │   ! warn: {warn_txt}\n")
            self.err.flush()

    def on_guardrail(self, name: str, reason: str) -> None:
        self._guardrails += 1
        hint = _guardrail_action_hint(name)
        with self._lock:
            self._clear_spinner_locked()
            if self.err_ansi:
                line = (
                    f"  \033[2m├─\033[0m \033[33m!\033[0m \033[33m[guardrail:{name}]\033[0m"
                    f" \033[2m{reason} → {hint}\033[0m\n"
                )
            else:
                line = f"  ├─ [guardrail] {name} ({reason}) -> {hint}\n"
            self.err.write(line)
            self.err.flush()

    def on_compaction(self, before: int, after: int, cleared: int) -> None:
        with self._lock:
            self._clear_spinner_locked()
            if self.err_ansi:
                self.err.write(
                    f"  \033[2m├─ ≡ [compaction] tokens {before:,} → {after:,}"
                    f" · cleared={cleared}\033[0m\n"
                )
            else:
                self.err.write(
                    f"  ├─ [compaction] tokens {before} -> {after} cleared={cleared}\n"
                )
            self.err.flush()

    def render_answer(
        self,
        result: TurnResult,
        elapsed_s: float,
        *,
        in_tokens: int = 0,
        out_tokens: int = 0,
    ) -> None:
        tok_part = (
            f" · {_fmt_k(in_tokens)} in / {_fmt_k(out_tokens)} out"
            if (in_tokens or out_tokens)
            else ""
        )
        guard_part = f" · guardrails={self._guardrails}" if self._guardrails else ""
        if self.err_ansi:
            self.err.write(
                f"  \033[2m└─ {self._steps} steps · {elapsed_s:.2f}s"
                f"{tok_part}{guard_part} · stop={result.stop_reason}\033[0m\n"
            )
        else:
            self.err.write(
                f"  └─ steps={self._steps} elapsed={elapsed_s:.2f}s"
                f"{tok_part}{guard_part} (stop_reason={result.stop_reason})\n"
            )
        self.err.flush()

        badge = "\033[1;36m◆\033[0m \033[1mTapPulse\033[0m" if self.out_ansi else "◆ TapPulse"
        body = _render_markdown_tty(result.final_output.strip(), self.out_ansi)
        self.out.write(f"\n{badge}\n{body}\n\n")
        self.out.flush()


def _answer(agent: Agent, display: _TurnDisplay, text: str) -> TurnResult:
    in_before = agent.state.total_input_tokens
    out_before = agent.state.total_output_tokens
    display.start()
    try:
        result = agent.run_turn(text)
    finally:
        elapsed_s = display.stop()
    display.render_answer(
        result,
        elapsed_s,
        in_tokens=agent.state.total_input_tokens - in_before,
        out_tokens=agent.state.total_output_tokens - out_before,
    )
    return result


def _new_agent(
    llm: ChatClient, registry: Registry, prompt: str, trace_dir: Path
) -> tuple[Agent, _TurnDisplay]:
    display = _TurnDisplay()
    agent = Agent(
        llm,
        registry,
        prompt,
        run_version="adhoc",
        prompt_version=DEFAULT_PROMPT_VERSION,
        trace_path=trace_dir / "sessions.jsonl",
        on_step=display.on_step,
        on_guardrail=display.on_guardrail,
        on_compaction=display.on_compaction,
    )
    return agent, display


def _load_session_for_report(sessions_path: Path, trace_id: str | None) -> dict[str, Any]:
    if not sessions_path.exists():
        raise FileNotFoundError(f"未找到会话轨迹文件：{sessions_path}")
    records = [
        json.loads(line)
        for line in sessions_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if not records:
        raise ValueError(f"轨迹文件为空：{sessions_path}")
    if trace_id is None:
        return records[-1]
    for rec in reversed(records):
        if rec.get("trace_id") == trace_id or rec.get("session_id") == trace_id:
            return rec
    raise KeyError(f"未在 {sessions_path} 中找到 trace_id={trace_id}")


def _export_cli_report(trace_dir: Path, trace_id: str | None, out_dir: Path | None) -> int:
    sessions_path = trace_dir / "sessions.jsonl"
    try:
        record = _load_session_for_report(sessions_path, trace_id)
    except (FileNotFoundError, ValueError, KeyError) as exc:
        print(f"报告导出失败：{exc}", file=sys.stderr)
        return 2
    target = out_dir or (trace_dir / "reports" / str(record.get("trace_id") or "latest"))
    report_path = build_report(record, target)
    print(report_path)
    return 0


def _rel_display(path: Path) -> str:
    try:
        return path.resolve().relative_to(PROJECT_ROOT.resolve()).as_posix()
    except ValueError:
        return str(path)


def _inspect_cli_trace(
    trace_dir: Path, trace_id: str | None, target: str, ansi: bool
) -> int:
    sessions_path = trace_dir / "sessions.jsonl"
    try:
        record = _load_session_for_report(sessions_path, trace_id)
    except (FileNotFoundError, ValueError, KeyError) as exc:
        print(f"轨迹读取失败：{exc}", file=sys.stderr)
        return 2
    print(render_trace(record, target, ansi=ansi, trace_file=_rel_display(sessions_path)))
    return 0


def _print_trace_summary(
    snap: dict[str, Any], ansi: bool, arg: str = "", trace_file: str | None = None
) -> None:
    rendered = render_trace(snap, arg, ansi=ansi, trace_file=trace_file)
    print(f"\n{rendered}\n" if ansi else rendered)


@contextlib.contextmanager
def _open_data_source(raw_path: Path) -> Iterator[tuple[Path, str]]:
    if not raw_path.is_file():
        raise FileNotFoundError(
            f"找不到数据文件：{raw_path}（默认库可通过 python data/generate_db.py 生成，"
            "或通过 --db 指定自有 SQLite .db / .csv 文件）"
        )
    if raw_path.suffix.lower() != ".csv":
        yield raw_path, raw_path.name
        return
    import pandas as pd

    table_name = re.sub(r"[^0-9A-Za-z_]", "_", raw_path.stem).strip("_") or "custom_data"
    if table_name[0].isdigit():
        table_name = f"t_{table_name}"
    with tempfile.TemporaryDirectory(prefix="tappulse_csv_") as tmp_dir:
        tmp_db = Path(tmp_dir) / f"{table_name}.sqlite"
        df = pd.read_csv(raw_path)
        conn = sqlite3.connect(tmp_db)
        try:
            df.to_sql(table_name, conn, index=False, if_exists="replace")
            conn.commit()
        finally:
            conn.close()
        yield tmp_db, f"{raw_path.name} → {table_name} ({len(df)} rows)"


def _print_help(ansi: bool) -> None:
    lines = (
        ("直接输入业务问题", "自动规划只读工具链、下钻归因或审计数据质量"),
        ("/trace", "展开当前会话 OTel 瀑布树（全轮次 + 完整 SQL + Token/耗时）"),
        ("/trace S3", "下钻查看指定步骤的 Span 元数据、入参与格式化返回载荷"),
        ("/trace 1|full", "只看指定轮次，或全会话附带返回摘要"),
        ("/report [目录]", "从当前会话轨迹渲染 Markdown 诊断报告与 PNG 图表"),
        ("/new", "清空上下文开启新会话"),
        ("/exit", "保存轨迹并退出"),
    )
    if ansi:
        print("\n  \033[1;36m◆ 快捷指令\033[0m")
        for cmd, desc in lines:
            print(f"  \033[2m├─\033[0m \033[36m{cmd:<16}\033[0m \033[2m{desc}\033[0m")
        print()
    else:
        for cmd, desc in lines:
            print(f"  {cmd:<16} {desc}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tappulse", description="TapPulse data analysis agent"
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite (.db/.sqlite) or CSV (.csv) file path",
    )
    parser.add_argument("--trace-dir", type=Path, default=DEFAULT_TRACE_DIR)
    sub = parser.add_subparsers(dest="command", required=False)
    sub.add_parser(
        "chat",
        help="interactive multi-turn session (/trace inspect trace, /report export charts)",
    )
    ask = sub.add_parser("ask", help="ask a single question")
    ask.add_argument("question")
    rep = sub.add_parser("report", help="render Markdown report and charts from a recorded trace")
    rep.add_argument("--trace-id", default=None, help="trace_id or session_id (default: latest)")
    rep.add_argument("--out", type=Path, default=None, help="output directory for report.md & PNGs")
    tr = sub.add_parser("trace", help="inspect OTel span waterfall or step detail of a trace")
    tr.add_argument("target", nargs="?", default="", help="optional: S3 (step), 1 (turn), or full")
    tr.add_argument("--trace-id", default=None, help="trace_id or session_id (default: latest)")
    args = parser.parse_args(argv)
    command = args.command or "chat"

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    _enable_windows_console()
    out_ansi = _supports_ansi(sys.stdout)

    if command == "report":
        return _export_cli_report(args.trace_dir, args.trace_id, args.out)
    if command == "trace":
        return _inspect_cli_trace(args.trace_dir, args.trace_id, args.target, out_ansi)

    try:
        settings = load_settings()
    except ValueError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2
    llm = OpenAIChat(settings.agent, enable_thinking=settings.enable_thinking)
    prompt = load_system_prompt()
    try:
        with _open_data_source(args.db) as (resolved_db, db_label):
            session_prompt = prompt
            if args.db.resolve() != DEFAULT_DB_PATH.resolve():
                session_prompt = (
                    f"{prompt}\n\n[外部数据源提示] 当前会话已挂载外部自定义数据源（{db_label}），"
                    "并非默认 TapPulse 业务库。回答指标问题时必须先调用 get_schema 核对表名与列名，"
                    "再调用 run_sql 对全表执行 SQL 聚合查询（严禁仅凭抽样行估算），"
                    "并引用 run_sql 的步骤编号作答。"
                )
            registry = build_registry(resolved_db)
            try:
                agent, display = _new_agent(llm, registry, session_prompt, args.trace_dir)
                write_manifest(
                    args.trace_dir / "run_manifest.json",
                    session_prompt,
                    registry.schemas,
                    agent.trace.run_config,
                )
                if command == "ask":
                    with agent:
                        _answer(agent, display, args.question)
                    return 0
                trace_rel = _rel_display(args.trace_dir / "sessions.jsonl")
                if out_ansi:
                    print(
                        f"\n\033[1;36m◆\033[0m \033[1mTapPulse\033[0m"
                        f"  \033[2m{settings.agent.model} · {db_label} (RO)"
                        f" · trace → {trace_rel}\033[0m"
                    )
                    print(
                        "  \033[2m直接输入问题开始诊断  |  /trace 查看轨迹  |  /report 导出图表"
                        "  |  /new 新会话  |  /help 帮助  |  /exit 退出\033[0m\n"
                    )
                else:
                    print(
                        f"◆ TapPulse ({settings.agent.model} · {db_label} RO"
                        f" · trace -> {trace_rel})"
                    )
                    print(
                        "  直接输入问题开始诊断 | /trace 查看轨迹"
                        " | /report 导出图表 | /new 新会话 | /help 帮助 | /exit 退出"
                    )
                prompt_str = "\033[1;36m❯\033[0m " if out_ansi else "❯ "
                while True:
                    try:
                        text = input(prompt_str).strip()
                    except (EOFError, KeyboardInterrupt):
                        print()
                        break
                    if not text:
                        continue
                    if text in ("/exit", "exit", "quit"):
                        break
                    if text in ("/help", "?"):
                        _print_help(out_ansi)
                        continue
                    if text == "/new":
                        agent.close()
                        agent, display = _new_agent(llm, registry, session_prompt, args.trace_dir)
                        print("  \033[2m↺ 已开启新会话\033[0m" if out_ansi else "已开启新会话。")
                        continue
                    if text == "/trace" or text.startswith("/trace "):
                        trace_arg = text[len("/trace") :].strip()
                        _print_trace_summary(
                            agent.snapshot_record(), out_ansi, trace_arg, trace_file=trace_rel
                        )
                        continue
                    if text == "/report" or text.startswith("/report "):
                        custom = text[len("/report") :].strip()
                        snap = agent.snapshot_record()
                        if not snap.get("turns"):
                            print("当前会话尚无已完成轮次，无法导出报告。", file=sys.stderr)
                            continue
                        short_id = str(snap["trace_id"])[:8]
                        out_dir = Path(custom) if custom else args.trace_dir / "reports" / short_id
                        report_path = build_report(snap, out_dir)
                        summaries = dict(summarize_report_charts(snap))
                        pngs = sorted(out_dir.glob("*.png"))
                        if out_ansi:
                            print(
                                f"  \033[32m✓\033[0m 诊断报告与 {len(pngs)} 张确定性图表已生成"
                                "（按住 Ctrl 点击路径即可打开）："
                            )
                            print(f"    \033[2m├─\033[0m \033[36m{_rel_display(report_path)}\033[0m"
                                  "  \033[2m完整对话 + 证据表 + 嵌入图表\033[0m")
                            for idx_p, fp in enumerate(pngs):
                                branch = "└─" if idx_p == len(pngs) - 1 else "├─"
                                desc = summaries.get(fp.name, "")
                                desc_part = f"  \033[2m{desc}\033[0m" if desc else ""
                                print(
                                    f"    \033[2m{branch}\033[0m "
                                    f"\033[36m{_rel_display(fp)}\033[0m{desc_part}"
                                )
                            print()
                        else:
                            rel_rep = _rel_display(report_path)
                            print(f"报告已导出：{rel_rep}（含 {len(pngs)} 张图表）")
                            for fp in pngs:
                                desc = summaries.get(fp.name, "")
                                print(f"  - {_rel_display(fp)}" + (f" | {desc}" if desc else ""))
                        continue
                    try:
                        _answer(agent, display, text)
                    except BaseException as exc:
                        agent.close()
                        if isinstance(exc, KeyboardInterrupt):
                            print("\n已中断当前会话。", file=sys.stderr)
                            return 130
                        print(
                            f"本会话已崩溃（{type(exc).__name__}: {exc}），Trace 已写入。",
                            file=sys.stderr,
                        )
                        raise
                agent.close()
                return 0
            finally:
                registry.close()
    except FileNotFoundError as exc:
        print(f"数据文件错误：{exc}", file=sys.stderr)
        return 2
