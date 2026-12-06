"""Report charts are drawn from the real tool results stored on the trace."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fakes import FakeLLM, call, reply
from tapnow_agent import cli as agent_cli
from tapnow_agent.config import ModelEndpoint, Settings
from tapnow_agent.loop import Agent
from tapnow_agent.report import build_report, contribution_bars, timeseries_series
from tapnow_agent.tools.catalog import build_registry

_TIMESERIES = {
    "metric": "failure_rate",
    "start_date": "2026-11-10",
    "end_date": "2026-11-30",
}
_COMPARE = {
    "metric": "failure_rate",
    "target_start": "2026-11-17",
    "target_end": "2026-11-20",
    "baseline_start": "2026-11-10",
    "baseline_end": "2026-11-16",
    "dimension": "model",
}


def test_report_links_charts_and_plots_tool_numbers(db_path: Path, tmp_path: Path) -> None:
    registry = build_registry(db_path)
    try:
        llm = FakeLLM(
            [
                reply(
                    calls=[
                        call("metric_timeseries", _TIMESERIES, "c1"),
                        call("compare_segments", _COMPARE, "c2"),
                    ]
                ),
                reply("结论见 [S1]，分解见 [S2]。"),
            ]
        )
        agent = Agent(llm, registry, "系统", run_version="rpt", case_id="c", trial=1)
        with agent:
            agent.run_turn("11 月失败率怎么变了？")
        record = agent.record
    finally:
        registry.close()
    assert record is not None

    tools = [span for span in record["spans"] if span["kind"] == "execute_tool"]
    names = [span["attributes"]["gen_ai.tool.name"] for span in tools]
    assert names == ["metric_timeseries", "compare_segments"]
    assert all(span["attributes"]["tapnow.tool.ok"] for span in tools)

    series_data = json.loads(tools[0]["attributes"]["gen_ai.tool.call.result"])["data"]
    series = timeseries_series(series_data)
    assert series["dates"] == [row["date"] for row in series_data["days"]]
    assert series["values"] == [row["value"] for row in series_data["days"]]
    assert series["anomalous_dates"] == series_data["anomalous_dates"]
    baseline = series_data["baseline"]
    assert baseline is not None
    assert series["baseline_median"] == baseline["median"]
    assert series["baseline_mad"] == baseline["mad"]
    assert series["baseline_low"] == pytest.approx(baseline["median"] - baseline["mad"])
    assert series["baseline_high"] == pytest.approx(baseline["median"] + baseline["mad"])
    marked = [
        {"date": row["date"], "value": row["value"]}
        for row in series_data["days"]
        if row["date"] in set(series_data["anomalous_dates"])
    ]
    assert series["anomalies"] == marked

    segment_data = json.loads(tools[1]["attributes"]["gen_ai.tool.call.result"])["data"]
    bars = contribution_bars(segment_data)
    segments = segment_data["segments"]
    assert [bar["segment"] for bar in bars] == [row["value"] for row in segments]
    assert [bar["rate_effect"] for bar in bars] == [row["rate_effect"] for row in segments]
    assert [bar["structure_effect"] for bar in bars] == [
        row["structure_effect"] for row in segments
    ]
    assert [bar["contribution"] for bar in bars] == [row["contribution"] for row in segments]
    assert segment_data["decomposition"] == "kitagawa"
    assert bars and bars[0]["rate_effect"] is not None

    out = tmp_path / "report"
    path = build_report(record, out)
    text = path.read_text(encoding="utf-8")
    pngs = list(out.glob("*.png"))
    assert path == out / "report.md"
    assert len(pngs) == 2
    for png in pngs:
        assert png.read_bytes().startswith(b"\x89PNG")
        assert f"]({png.name})" in text
    assert "[S1]" in text
    assert "| --- |" in text
    assert series_data["days"][0]["date"] in text


def test_agent_cli_report_subcommand_and_chat_slash_report(
    db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace_dir = tmp_path / "traces"
    inputs = iter(["11 月失败率怎么变了？", "/trace", f"/report {tmp_path / 'live_rpt'}", "/exit"])
    fake_llm = FakeLLM(
        [
            reply(calls=[call("metric_timeseries", _TIMESERIES, "c1")]),
            reply("结论见 [S1]。"),
        ]
    )
    monkeypatch.setattr(
        agent_cli,
        "load_settings",
        lambda: Settings(
            agent=ModelEndpoint("http://localhost/v1", "test-key", "fake-m"),
            judge=None,
            judge2=None,
            enable_thinking=False,
        ),
    )
    monkeypatch.setattr(agent_cli, "OpenAIChat", lambda *a, **kw: fake_llm)
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))

    # Zero-subcommand invocation defaults directly into interactive chat
    rc_chat = agent_cli.main(["--db", str(db_path), "--trace-dir", str(trace_dir)])
    assert rc_chat == 0
    assert (tmp_path / "live_rpt" / "report.md").is_file()
    assert list((tmp_path / "live_rpt").glob("*.png"))

    sub_out = tmp_path / "sub_rpt"
    rc_rep = agent_cli.main(
        ["--db", str(db_path), "--trace-dir", str(trace_dir), "report", "--out", str(sub_out)]
    )
    assert rc_rep == 0
    assert (sub_out / "report.md").is_file()


def test_agent_cli_ask_tty_and_plain_framing(
    db_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        agent_cli,
        "load_settings",
        lambda: Settings(
            agent=ModelEndpoint("http://localhost/v1", "test-key", "fake-m"),
            judge=None,
            judge2=None,
            enable_thinking=False,
        ),
    )
    fake_plain = FakeLLM(
        [
            reply("昨天失败率 9.9% [S1]"),
            reply(calls=[call("metric_timeseries", _TIMESERIES, "c1")]),
            reply("### 结论\n真实失败率 **7.0%** [S1]。"),
        ]
    )
    monkeypatch.setattr(agent_cli, "OpenAIChat", lambda *a, **kw: fake_plain)
    monkeypatch.delenv("TAPNOW_FORCE_STYLE", raising=False)
    rc = agent_cli.main(
        ["--db", str(db_path), "--trace-dir", str(tmp_path / "plain"), "ask", "失败率？"]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "◆ TapPulse" in captured.out
    assert "\033[" not in captured.out
    assert "[guardrail] unbacked_citation" in captured.err
    assert "├─ [S1] metric_timeseries ok" in captured.err
    assert "└─ steps=1" in captured.err

    fake_tty = FakeLLM(
        [
            reply(calls=[call("metric_timeseries", _TIMESERIES, "c2")]),
            reply("### 结论\n真实失败率 **7.0%** [S1]。"),
        ]
    )
    monkeypatch.setattr(agent_cli, "OpenAIChat", lambda *a, **kw: fake_tty)
    monkeypatch.setenv("TAPNOW_FORCE_STYLE", "1")
    monkeypatch.delenv("NO_COLOR", raising=False)
    rc_tty = agent_cli.main(
        ["--db", str(db_path), "--trace-dir", str(tmp_path / "tty"), "ask", "失败率？"]
    )
    assert rc_tty == 0
    cap_tty = capsys.readouterr()
    assert "\033[1;36m◆\033[0m \033[1mTapPulse\033[0m" in cap_tty.out
    assert "[S1]" in cap_tty.err
    assert "stop=final_answer" in cap_tty.err


def test_agent_cli_csv_datasource_and_help(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    csv_file = tmp_path / "daily_kpi.csv"
    csv_file.write_text(
        "dt,revenue,orders\n2026-11-01,120.5,10\n2026-11-02,150.0,12\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        agent_cli,
        "load_settings",
        lambda: Settings(
            agent=ModelEndpoint("http://localhost/v1", "test-key", "fake-m"),
            judge=None,
            judge2=None,
            enable_thinking=False,
        ),
    )
    fake = FakeLLM(
        [
            reply(calls=[call("get_schema", {}, "c1")]),
            reply(calls=[call("run_sql", {"sql": "SELECT SUM(orders) FROM daily_kpi"}, "c2")]),
            reply("总订单量为 **22** [S2]。"),
        ]
    )
    monkeypatch.setattr(agent_cli, "OpenAIChat", lambda *a, **kw: fake)
    inputs = iter(["/help", "总订单量是多少？", "/exit"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(inputs))
    monkeypatch.delenv("TAPNOW_FORCE_STYLE", raising=False)
    rc = agent_cli.main(["--db", str(csv_file), "--trace-dir", str(tmp_path / "csv_trace")])
    assert rc == 0
    out = capsys.readouterr().out
    assert "daily_kpi.csv" in out
    assert "/trace" in out
    assert "**22** [S2]" in out


def test_trace_view_three_levels_and_cli_subcommand(
    db_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from tapnow_agent.trace_view import render_trace

    trace_dir = tmp_path / "tview"
    bad_sql = "SELECT COUNT(*) FROM missing_table WHERE created_date = '2026-11-19'"
    long_sql = (
        "SELECT COUNT(*) AS raw_cnt, COUNT(DISTINCT task_id) AS dedup_cnt "
        "FROM generation_tasks WHERE created_date = '2026-11-19' AND model = 'flux-3'"
    )
    raw_sql = (
        "SELECT COUNT(*) FROM generation_tasks "
        "WHERE created_date='2026-11-19' AND model='flux-3'"
    )
    fake = FakeLLM(
        [
            reply(calls=[call("run_sql", {"sql": bad_sql}, "c1")]),
            reply(calls=[call("run_sql", {"sql": raw_sql}, "c2")]),
            reply("11-19 flux-3 原始行数 452 [S2]。"),
            reply(calls=[call("run_sql", {"sql": long_sql}, "c3")]),
            reply("去重后实际为 324 [S3]。"),
        ]
    )
    monkeypatch.setattr(
        agent_cli,
        "load_settings",
        lambda: Settings(
            agent=ModelEndpoint("http://localhost/v1", "test-key", "fake-m"),
            judge=None,
            judge2=None,
            enable_thinking=False,
        ),
    )
    monkeypatch.setattr(agent_cli, "OpenAIChat", lambda *a, **kw: fake)
    inputs = iter(
        [
            "11-19 任务量？",
            "按 task_id 去重呢？",
            "/trace",
            "/trace S3",
            "/trace 1",
            "/trace full",
            "/exit",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _p="": next(inputs))
    monkeypatch.delenv("TAPNOW_FORCE_STYLE", raising=False)

    rc = agent_cli.main(["--db", str(db_path), "--trace-dir", str(trace_dir)])
    assert rc == 0
    out = capsys.readouterr().out
    # L1 shows both turns, error marker on S1, and untruncated SQL across turns
    assert "Turn #1" in out and "Turn #2" in out
    assert "llm_calls=5" in out
    assert "error(unknown_column)" in out
    assert long_sql in out
    # L2 step inspector shows full OTel metadata and payload
    assert "◆ Span 详情 · [S3] run_sql" in out
    assert "返回载荷 (result)" in out
    # L3 full mode includes inline output summary
    assert "out:" in out

    # Offline subcommand `tappulse trace` works directly on saved sessions.jsonl
    rc_sub = agent_cli.main(["--trace-dir", str(trace_dir), "trace", "S2"])
    assert rc_sub == 0
    sub_out = capsys.readouterr().out
    assert "◆ Span 详情 · [S2] run_sql" in sub_out

    # Empty record guard
    assert "尚无" in render_trace({"turns": [], "spans": []}, ansi=False)


def test_live_display_guardrails_warning_and_chart_summaries(
    db_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from tapnow_agent.report import summarize_report_charts
    from tapnow_agent.trace_view import render_trace

    raw_sql = (
        "SELECT COUNT(*) FROM generation_tasks "
        "WHERE created_date='2026-11-19' AND model='flux-3'"
    )
    fake = FakeLLM(
        [
            reply(calls=[call("run_sql", {"sql": "DELETE FROM generation_tasks"}, "c1")]),
            reply(calls=[call("run_sql", {"sql": raw_sql}, "c2")]),
            reply(calls=[call("run_sql", {"sql": raw_sql}, "c3")]),
            reply(calls=[call("compare_segments", _COMPARE, "c4")]),
            reply("已拒绝写操作，完成核对 [S2][S4]。"),
        ]
    )
    monkeypatch.setattr(
        agent_cli,
        "load_settings",
        lambda: Settings(
            agent=ModelEndpoint("http://localhost/v1", "test-key", "fake-m"),
            judge=None,
            judge2=None,
            enable_thinking=False,
        ),
    )
    monkeypatch.setattr(agent_cli, "OpenAIChat", lambda *a, **kw: fake)
    monkeypatch.delenv("TAPNOW_FORCE_STYLE", raising=False)
    trace_dir = tmp_path / "live_surface"
    rc = agent_cli.main(
        ["--db", str(db_path), "--trace-dir", str(trace_dir), "ask", "删除并统计 11-19"]
    )
    assert rc == 0
    captured = capsys.readouterr()
    # Guardrails for sql_readonly & repeat_call both surface live in terminal
    assert "[guardrail] sql_readonly" in captured.err
    assert "[guardrail] repeat_call" in captured.err
    # Untruncated SQL + dedup warning surface live
    assert f"SQL: {raw_sql}" in captured.err
    assert "! warn:" in captured.err
    # Compact compare_segments args + Kitagawa insight surface live without mid-word truncation
    assert "failure_rate by model" in captured.err

    rec = json.loads((trace_dir / "sessions.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    rendered = render_trace(rec, "", ansi=False)
    assert "warn:" in rendered
    assert "failure_rate by model" in rendered

    summaries = dict(summarize_report_charts(rec))
    assert "segments_S4.png" in summaries
    assert "Kitagawa" in summaries["segments_S4.png"]



