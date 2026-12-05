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
from tapnow_agent.report import build_report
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
_MD_CITE_RE = re.compile(r"(\[S\d+\])")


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
    styled = _MD_HEADING_RE.sub(r"\033[1;36m\2\033[0m", text)
    styled = _MD_BOLD_RE.sub(r"\033[1;97m\1\033[0m", styled)
    styled = _MD_CITE_RE.sub(r"\033[36m\1\033[0m", styled)
    return styled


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
        args = " ".join(step.arguments.split())[:_ARGS_PREVIEW]
        with self._lock:
            self._clear_spinner_locked()
            if self.err_ansi:
                if step.cache_hit:
                    icon, tag = "\033[36m↺\033[0m", "cache"
                elif step.ok:
                    icon, tag = "\033[32m✓\033[0m", "ok"
                else:
                    icon, tag = "\033[33m!\033[0m", "error"
                line = (
                    f"  \033[2m├─\033[0m {icon} \033[1m[{step.step_id}]\033[0m {step.tool}"
                    f" \033[2m· {tag} · rows={step.row_count} · {duration_ms}ms  {args}\033[0m\n"
                )
            else:
                flag = "cache" if step.cache_hit else ("ok" if step.ok else "error")
                line = (
                    f"  ├─ [{step.step_id}] {step.tool} {flag} rows={step.row_count}"
                    f" ({duration_ms}ms) {args}\n"
                )
            self.err.write(line)
            self.err.flush()

    def on_guardrail(self, name: str, reason: str) -> None:
        with self._lock:
            self._clear_spinner_locked()
            if self.err_ansi:
                line = (
                    f"  \033[2m├─\033[0m \033[33m!\033[0m \033[33m[guardrail:{name}]\033[0m"
                    f" \033[2m{reason} → 拦截无依据捷径，重调只读工具\033[0m\n"
                )
            else:
                line = f"  ├─ [guardrail] {name} ({reason}) -> 拦截无依据捷径，重调只读工具\n"
            self.err.write(line)
            self.err.flush()

    def render_answer(self, result: TurnResult, elapsed_s: float) -> None:
        if self.err_ansi:
            self.err.write(
                f"  \033[2m└─ {self._steps} steps · {elapsed_s:.2f}s"
                f" · stop={result.stop_reason}\033[0m\n"
            )
        else:
            self.err.write(
                f"  └─ steps={self._steps} elapsed={elapsed_s:.2f}s"
                f" (stop_reason={result.stop_reason})\n"
            )
        self.err.flush()

        badge = "\033[1;36m◆\033[0m \033[1mTapPulse\033[0m" if self.out_ansi else "◆ TapPulse"
        body = _render_markdown_tty(result.final_output.strip(), self.out_ansi)
        self.out.write(f"\n{badge}\n{body}\n\n")
        self.out.flush()


def _answer(agent: Agent, display: _TurnDisplay, text: str) -> TurnResult:
    display.start()
    try:
        result = agent.run_turn(text)
    finally:
        elapsed_s = display.stop()
    display.render_answer(result, elapsed_s)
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
                        files = [report_path, *sorted(out_dir.glob("*.png"))]
                        if out_ansi:
                            print(
                                "  \033[32m✓\033[0m 报告与图表已生成"
                                "（按住 Ctrl 点击路径即可在编辑器打开）："
                            )
                            for fp in files:
                                print(f"    \033[36m{_rel_display(fp)}\033[0m")
                            print()
                        else:
                            print(f"报告已导出：{_rel_display(report_path)}")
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
