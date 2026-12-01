"""Main application window."""

from __future__ import annotations

from PySide6.QtWidgets import QMainWindow, QWidget

from gentree.ui import theme


class MainWindow(QMainWindow):
    """Top-level window. Blank in M0; the tree view is added in M4."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(theme.WINDOW_TITLE)
        self.resize(theme.DEFAULT_WINDOW_WIDTH, theme.DEFAULT_WINDOW_HEIGHT)
