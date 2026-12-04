"""Smoke tests verifying package imports and config loading."""

import pytest

import tapnow_agent
import tapnow_eval
from tapnow_agent import config


def test_packages_importable() -> None:
    assert tapnow_agent.__doc__ is not None
    assert tapnow_eval.__doc__ is not None


def test_judge_falls_back_to_agent_credentials(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "JUDGE_MODEL", "JUDGE_BASE_URL",
                "JUDGE_API_KEY", "JUDGE2_MODEL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LLM_BASE_URL", "http://x/v1")
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("LLM_MODEL", "agent-m")
    monkeypatch.setenv("JUDGE_MODEL", "judge-m")
    settings = config.load_settings(tmp_path / "missing.env")
    assert settings.judge is not None
    assert (settings.judge.base_url, settings.judge.api_key) == ("http://x/v1", "k")
    assert settings.judge2 is None


def test_missing_model_fails_fast(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.delenv("LLM_MODEL", raising=False)
    with pytest.raises(ValueError):
        config.load_settings(tmp_path / "missing.env")
