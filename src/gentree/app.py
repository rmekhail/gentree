"""Application bootstrap: creates the QApplication and the main window."""

from __future__ import annotations

import sys
from collections.abc import Sequence

from PySide6.QtWidgets import QApplication

from gentree import __version__
from gentree.ui.main_window import MainWindow

APP_NAME = "Gentree"


def create_app(argv: Sequence[str] | None = None) -> QApplication:
    """Return the running QApplication, creating it if needed."""
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    app = QApplication(list(argv) if argv is not None else sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    return app


def main(argv: Sequence[str] | None = None) -> int:
    """Run the Gentree desktop app and return the process exit code."""
    app = create_app(argv)
    window = MainWindow()
    window.show()
    return app.exec()
