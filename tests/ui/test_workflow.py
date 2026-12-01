"""End-to-end UI workflow tests (offscreen)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from pytestqt.qtbot import QtBot

from gentree.ui.main_window import MainWindow


def test_main_window_opens_blank(qtbot: QtBot) -> None:
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    assert window.isVisible()
    assert window.windowTitle() == "Gentree"


def test_package_entry_point_importable() -> None:
    import gentree.__main__  # noqa: F401
    from gentree.app import main

    assert callable(main)


def test_python_dash_m_gentree_runs_and_exits_cleanly() -> None:
    """Running the `gentree` package as __main__ opens the window; a timer quits it."""
    code = (
        "import sys\n"
        "from PySide6.QtCore import QTimer\n"
        "import runpy\n"
        "from gentree.app import create_app\n"
        "app = create_app(sys.argv)\n"
        "QTimer.singleShot(200, app.quit)\n"
        "runpy.run_module('gentree', run_name='__main__')\n"
    )
    src = str(Path(__file__).resolve().parents[2] / "src")
    pythonpath = os.pathsep.join(p for p in (src, os.environ.get("PYTHONPATH", "")) if p)
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": pythonpath}
    result = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, timeout=30, check=False
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
