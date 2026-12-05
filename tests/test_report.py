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
    inputs = iter(["11 月失败率怎么变了？", f"/report {tmp_path / 'live_rpt'}", "/exit"])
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

    rc_chat = agent_cli.main(["--db", str(db_path), "--trace-dir", str(trace_dir), "chat"])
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

