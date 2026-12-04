"""Smoke tests verifying package imports."""

import tapnow_agent
import tapnow_eval


def test_packages_importable() -> None:
    assert tapnow_agent.__doc__ is not None
    assert tapnow_eval.__doc__ is not None
