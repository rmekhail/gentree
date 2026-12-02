"""Application bootstrap: creates the QApplication and the main window."""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QApplication

from gentree import __version__
from gentree.core.codec import FILE_EXTENSION
from gentree.core.persistence import Preferences, RecentFiles, read_document
from gentree.core.schema import InvalidTreeFile, TreeDocument
from gentree.ui.main_window import MainWindow

APP_NAME = "Gentree"
UNTITLED_STEM = "untitled"
RECENT_STORE_NAME = "recent.json"
PREFERENCES_STORE_NAME = "preferences.json"
DATA_DIR_ENV = "GENTREE_DATA_DIR"
"""Overrides the app-data directory (tests / portable runs; not a user setting)."""

log = logging.getLogger(__name__)


def create_app(argv: Sequence[str] | None = None) -> QApplication:
    """Return the running QApplication, creating it if needed."""
    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    app = QApplication(list(argv) if argv is not None else sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    return app


def data_dir() -> Path:
    """The app-data directory: ``$GENTREE_DATA_DIR`` if set, else ``AppDataLocation``."""
    override = os.environ.get(DATA_DIR_ENV)
    if override:
        return Path(override)
    return Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation))


def untitled_path() -> Path:
    """Where untitled documents are autosaved: ``<data dir>/untitled.gtree``."""
    return data_dir() / f"{UNTITLED_STEM}{FILE_EXTENSION}"


def load_untitled(path: Path) -> TreeDocument | None:
    """The previous session's untitled document, or None (missing or unreadable)."""
    if not path.exists():
        return None
    try:
        return read_document(path)
    except (OSError, InvalidTreeFile) as exc:
        log.warning("starting a new document; could not reopen %s: %s", path, exc)
        return None


def main(argv: Sequence[str] | None = None) -> int:
    """Run the Gentree desktop app and return the process exit code."""
    app = create_app(argv)
    path = untitled_path()
    recent = RecentFiles(data_dir() / RECENT_STORE_NAME)
    preferences = Preferences(data_dir() / PREFERENCES_STORE_NAME)
    # Reopen the previous untitled tree. If another instance holds its lock,
    # the window shows it read-only.
    window = MainWindow(
        load_untitled(path),
        autosave_path=path,
        untitled_path=path,
        recent=recent,
        preferences=preferences,
    )
    window.show()
    code = app.exec()
    window.finish()  # in case the loop ended without a close event
    return code
