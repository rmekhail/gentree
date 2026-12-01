"""Shared pytest configuration.

UI tests run headless: force the offscreen Qt platform before any Qt import.
"""

import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def unicode_names() -> dict[str, str]:
    """Named Unicode test strings (RTL, CJK, combining marks, ZWJ emoji, newlines...)."""
    with (FIXTURES_DIR / "unicode_names.json").open(encoding="utf-8") as f:
        data: dict[str, str] = json.load(f)
    return data
