"""Tests for the core model."""

from __future__ import annotations

import ast
from pathlib import Path

import gentree.core

CORE_DIR = Path(gentree.core.__file__).parent


def test_core_has_no_qt_imports() -> None:
    offenders: list[str] = []
    for path in CORE_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                root = name.split(".")[0]
                if root in {"PySide6", "PyQt5", "PyQt6", "PySide2", "shiboken6"}:
                    offenders.append(f"{path.name}: {name}")
    assert offenders == []
