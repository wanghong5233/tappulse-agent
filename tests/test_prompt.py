"""System prompt rendering and the format contract it must keep."""

from __future__ import annotations

from tapnow_agent.prompts import PromptBuilder, load_system_prompt


def test_placeholders_are_rendered() -> None:
    text = load_system_prompt()
    assert "{" not in text
    assert "2026-12-01" in text and "2026-10-01" in text and "2026-11-30" in text


def test_prompt_keeps_the_five_section_contract() -> None:
    text = load_system_prompt()
    for heading in ("结论", "依据", "口径与假设", "局限", "建议下一步"):
        assert f"### {heading}" in text
    assert "[S#]" in text


def test_prompt_builder_separates_layers_and_optional_workspace_slot() -> None:
    builder = PromptBuilder.from_version()
    assert "TapPulse" in builder.role_and_invariants
    assert builder.runtime_environment.startswith("## 时间基准")
    assert builder.protocol_and_contract.startswith("## 工作方式")
    assert builder.render() == load_system_prompt()

    with_ctx = load_system_prompt(workspace_context="关注重点模型：seedance-2.5")
    assert "## 会话外部参考上下文" in with_ctx
    assert "关注重点模型：seedance-2.5" in with_ctx
