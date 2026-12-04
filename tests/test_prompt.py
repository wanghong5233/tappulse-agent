"""System prompt rendering and the format contract it must keep."""

from __future__ import annotations

from tapnow_agent.prompts import load_system_prompt


def test_placeholders_are_rendered() -> None:
    text = load_system_prompt()
    assert "{" not in text
    assert "2026-12-01" in text and "2026-10-01" in text and "2026-11-30" in text


def test_prompt_keeps_the_five_section_contract() -> None:
    text = load_system_prompt()
    for heading in ("结论", "依据", "口径与假设", "局限", "建议下一步"):
        assert f"### {heading}" in text
    assert "[S#]" in text
