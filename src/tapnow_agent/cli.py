"""Command-line entry: interactive chat, single question, or report export."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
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
        self.out_ansi = _supports_ansi(out)
        self.err_ansi = _supports_ansi(err)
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tapnow_agent", description="TapPulse data analysis agent"
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--trace-dir", type=Path, default=DEFAULT_TRACE_DIR)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser(
        "chat", help="interactive multi-turn session (/new new session, /report export report)"
    )
    ask = sub.add_parser("ask", help="ask a single question")
    ask.add_argument("question")
    rep = sub.add_parser("report", help="render Markdown report and charts from a recorded trace")
    rep.add_argument("--trace-id", default=None, help="trace_id or session_id (default: latest)")
    rep.add_argument("--out", type=Path, default=None, help="output directory for report.md & PNGs")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    _enable_windows_console()

    if args.command == "report":
        return _export_cli_report(args.trace_dir, args.trace_id, args.out)

    try:
        settings = load_settings()
    except ValueError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2
    llm = OpenAIChat(settings.agent, enable_thinking=settings.enable_thinking)
    prompt = load_system_prompt()
    registry = build_registry(args.db)
    out_ansi = _supports_ansi(sys.stdout)
    try:
        agent, display = _new_agent(llm, registry, prompt, args.trace_dir)
        write_manifest(
            args.trace_dir / "run_manifest.json",
            prompt,
            registry.schemas,
            agent.trace.run_config,
        )
        if args.command == "ask":
            with agent:
                _answer(agent, display, args.question)
            return 0
        trace_file = args.trace_dir / "sessions.jsonl"
        if out_ansi:
            print(
                f"\n\033[1;36m◆\033[0m \033[1mTapPulse\033[0m"
                f"  \033[2m{settings.agent.model} · SQLite RO · trace → {trace_file}\033[0m"
            )
            print(
                "  \033[2m输入业务问题开始诊断  |  /report 导出图表报告"
                "  |  /new 新会话  |  /exit 退出\033[0m\n"
            )
        else:
            print(f"◆ TapPulse ({settings.agent.model} · SQLite RO · trace -> {trace_file})")
            print("  输入业务问题开始诊断 | /report 导出图表报告 | /new 新会话 | /exit 退出")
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
            if text == "/new":
                agent.close()
                agent, display = _new_agent(llm, registry, prompt, args.trace_dir)
                print("  \033[2m↺ 已开启新会话\033[0m" if out_ansi else "已开启新会话。")
                continue
            if text == "/report" or text.startswith("/report "):
                custom = text[len("/report") :].strip()
                snap = agent.snapshot_record()
                if not snap.get("turns"):
                    print("当前会话尚无已完成轮次，无法导出报告。", file=sys.stderr)
                    continue
                out_dir = (
                    Path(custom)
                    if custom
                    else args.trace_dir / "reports" / str(snap["trace_id"])
                )
                report_path = build_report(snap, out_dir)
                msg = (
                    f"  \033[32m✓\033[0m 报告已导出：{report_path}"
                    if out_ansi
                    else f"报告已导出：{report_path}"
                )
                print(msg)
                continue
            try:
                _answer(agent, display, text)
            except BaseException as exc:
                agent.close()
                if isinstance(exc, KeyboardInterrupt):
                    print("\n已中断当前会话。", file=sys.stderr)
                    return 130
                print(
                    f"本会话已崩溃（{type(exc).__name__}: {exc}），Trace 已写入。", file=sys.stderr
                )
                raise
        agent.close()
        return 0
    finally:
        registry.close()
