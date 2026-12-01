"""Independent tester verification for M0 (Scaffold)."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import time
import tomllib
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QMainWindow
from pytestqt.qtbot import QtBot

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "gentree"

REQUIRED_SRC = [
    "__main__.py",
    "app.py",
    "controller.py",
    "core/model.py",
    "core/commands.py",
    "core/layout.py",
    "core/schema.py",
    "core/codec.py",
    "core/persistence.py",
    "ui/main_window.py",
    "ui/tree_view.py",
    "ui/tree_scene.py",
    "ui/node_item.py",
    "ui/edge_item.py",
    "ui/theme.py",
]


def test_package_layout_matches_spec() -> None:
    missing = [p for p in REQUIRED_SRC if not (SRC / p).is_file()]
    assert missing == []
    assert (ROOT / "docs" / "decisions.md").is_file()
    assert (ROOT / "tests" / "fixtures" / "unicode_names.json").is_file()
    assert (ROOT / "pyproject.toml").is_file()


def test_no_unexpected_modules_in_core_or_ui() -> None:
    def allowed(pkg: str) -> set[str]:
        return {"__init__.py"} | {p.split("/")[1] for p in REQUIRED_SRC if p.startswith(pkg + "/")}

    allowed_core = allowed("core")
    allowed_ui = allowed("ui")
    assert {p.name for p in (SRC / "core").glob("*.py")} == allowed_core
    assert {p.name for p in (SRC / "ui").glob("*.py")} == allowed_ui


def test_pyproject_config_is_sane() -> None:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    assert project["requires-python"].startswith(">=3.11")
    deps = " ".join(project["dependencies"]).lower()
    assert "pyside6" in deps
    assert "pymongo" in deps
    tool = data["tool"]
    assert "ruff" in tool
    assert tool["mypy"].get("strict") is True
    assert "pytest" in tool and "ini_options" in tool["pytest"]
    assert "tests" in tool["pytest"]["ini_options"]["testpaths"]


def test_main_opens_a_visible_main_window_and_returns_exit_code(qtbot: QtBot) -> None:
    """Call the real app.main(); inspect the top-level window from inside the loop."""
    from gentree.app import main

    seen: list[tuple[str, bool]] = []

    def inspect_and_quit() -> None:
        for w in QApplication.topLevelWidgets():
            if isinstance(w, QMainWindow) and w.isVisible():
                seen.append((w.windowTitle(), w.isVisible()))
                w.close()
        QApplication.quit()

    QTimer.singleShot(150, inspect_and_quit)
    rc = main([])
    _drain_late_quit_events()
    assert rc == 0
    assert ("Gentree", True) in seen


def _drain_late_quit_events() -> None:
    """Deliver events posted while main()'s loop was quitting, inside a local loop.

    Closing the last window (directly, or via the Quit event's close-all) posts
    a second ``QEvent.Quit`` that is still queued when ``exec()`` returns. If it
    were delivered later outside any loop (e.g. by a ``processEvents`` in test
    teardown), the application would be left "quitting" and every later
    ``QEventLoop.exec`` (``qtbot.wait``, timers, animations) would return at
    once. Delivering it here only ends this throwaway loop.
    """
    for _ in range(3):
        loop = QEventLoop()
        QTimer.singleShot(0, loop.quit)
        loop.exec()


def test_python_dash_m_gentree_stays_running_without_errors() -> None:
    """Literally run ``python -m gentree`` offscreen; it must enter the event loop."""
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "gentree"],
        env=env,
        cwd=str(ROOT.parent),  # not the repo, so the installed package is used
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        time.sleep(2.5)
        still_running = proc.poll() is None
    finally:
        proc.terminate()
        _out, err = proc.communicate(timeout=10)
    assert still_running, err.decode(errors="replace")
    assert b"Traceback" not in err


def test_ui_uses_no_literal_fonts_or_colors_outside_theme() -> None:
    banned = {"QColor", "QFont", "QPen", "QBrush", "QPalette"}
    offenders: list[str] = []
    for path in SRC.rglob("*.py"):
        if path.name == "theme.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in banned
                and any(isinstance(a, ast.Constant) for a in node.args)
            ):
                offenders.append(f"{path.relative_to(SRC)}:{node.lineno}")
    assert offenders == []
