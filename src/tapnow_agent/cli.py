"""Command-line entry: interactive chat or a single question."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from tapnow_agent.config import DEFAULT_DB_PATH, PROJECT_ROOT, load_settings
from tapnow_agent.llm import OpenAIChat
from tapnow_agent.loop import Agent, TurnResult
from tapnow_agent.prompts import DEFAULT_PROMPT_VERSION, load_system_prompt
from tapnow_agent.tools.catalog import build_registry
from tapnow_agent.tools.registry import Registry
from tapnow_agent.trace import write_manifest

DEFAULT_TRACE_DIR = PROJECT_ROOT / "traces" / "adhoc"
_ARGS_PREVIEW = 100


def _print_steps(agent: Agent, turn_index: int) -> None:
    for step in agent.state.evidence.values():
        if step.turn_index != turn_index:
            continue
        flag = "cache" if step.cache_hit else ("ok" if step.ok else "error")
        args = " ".join(step.arguments.split())[:_ARGS_PREVIEW]
        print(
            f"  [{step.step_id}] {step.tool} {flag} rows={step.row_count} {args}", file=sys.stderr
        )


def _answer(agent: Agent, text: str) -> TurnResult:
    result = agent.run_turn(text)
    _print_steps(agent, result.turn_index)
    print(f"\n{result.final_output}\n")
    print(f"(stop_reason={result.stop_reason})", file=sys.stderr)
    return result


def _new_agent(llm: OpenAIChat, registry: Registry, prompt: str, trace_dir: Path) -> Agent:
    return Agent(
        llm,
        registry,
        prompt,
        run_version="adhoc",
        prompt_version=DEFAULT_PROMPT_VERSION,
        trace_path=trace_dir / "sessions.jsonl",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tapnow_agent", description="TapPulse data analysis agent"
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--trace-dir", type=Path, default=DEFAULT_TRACE_DIR)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("chat", help="interactive multi-turn session (/new starts a new session)")
    ask = sub.add_parser("ask", help="ask a single question")
    ask.add_argument("question")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")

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
        print("会话已开始。/new 新会话，/exit 退出。")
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
