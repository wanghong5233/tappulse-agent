"""Command-line entry: interactive chat, single question, or report export."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from tapnow_agent.config import DEFAULT_DB_PATH, PROJECT_ROOT, load_settings
from tapnow_agent.llm import OpenAIChat
from tapnow_agent.loop import Agent, TurnResult
from tapnow_agent.prompts import DEFAULT_PROMPT_VERSION, load_system_prompt
from tapnow_agent.report import build_report
from tapnow_agent.state import Step
from tapnow_agent.tools.catalog import build_registry
from tapnow_agent.tools.registry import Registry
from tapnow_agent.trace import write_manifest

DEFAULT_TRACE_DIR = PROJECT_ROOT / "traces" / "adhoc"
_ARGS_PREVIEW = 100


def _print_step_live(step: Step, duration_ms: int) -> None:
    flag = "cache" if step.cache_hit else ("ok" if step.ok else "error")
    args = " ".join(step.arguments.split())[:_ARGS_PREVIEW]
    print(
        f"  [{step.step_id}] {step.tool} {flag} rows={step.row_count}"
        f" ({duration_ms}ms) {args}",
        file=sys.stderr,
        flush=True,
    )


def _print_guardrail_live(name: str, reason: str) -> None:
    print(
        f"  [guardrail] {name} ({reason}) -> 拦截无依据捷径，重新调用真实只读工具",
        file=sys.stderr,
        flush=True,
    )


def _answer(agent: Agent, text: str) -> TurnResult:
    result = agent.run_turn(text)
    print(f"\n{result.final_output}\n", flush=True)
    print(f"(stop_reason={result.stop_reason})", file=sys.stderr, flush=True)
    return result


def _new_agent(llm: OpenAIChat, registry: Registry, prompt: str, trace_dir: Path) -> Agent:
    return Agent(
        llm,
        registry,
        prompt,
        run_version="adhoc",
        prompt_version=DEFAULT_PROMPT_VERSION,
        trace_path=trace_dir / "sessions.jsonl",
        on_step=_print_step_live,
        on_guardrail=_print_guardrail_live,
    )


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
    try:
        agent = _new_agent(llm, registry, prompt, args.trace_dir)
        write_manifest(
            args.trace_dir / "run_manifest.json",
            prompt,
            registry.schemas,
            agent.trace.run_config,
        )
        if args.command == "ask":
            with agent:
                _answer(agent, args.question)
            return 0
        print("会话已开始。/new 新会话，/report 导出报告，/exit 退出。")
        while True:
            try:
                text = input("你> ").strip()
            except EOFError:
                break
            if not text:
                continue
            if text == "/exit":
                break
            if text == "/new":
                agent.close()
                agent = _new_agent(llm, registry, prompt, args.trace_dir)
                print("已开启新会话。")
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
                print(f"报告已导出：{report_path}")
                continue
            try:
                _answer(agent, text)
            except Exception as exc:
                agent.close()
                print(
                    f"本会话已崩溃（{type(exc).__name__}: {exc}），Trace 已写入。", file=sys.stderr
                )
                raise
        agent.close()
        return 0
    finally:
        registry.close()
