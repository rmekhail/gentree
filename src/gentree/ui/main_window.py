"""Main application window: hosts the tree view and the view actions."""

from __future__ import annotations

from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QMainWindow, QWidget

from gentree.controller import Controller
from gentree.core.schema import TreeDocument
from gentree.ui import theme
from gentree.ui.tree_scene import TreeScene
from gentree.ui.tree_view import TreeView


class MainWindow(QMainWindow):
    """Top-level window showing one document.

    With no ``document`` a new one (a single empty root) is created. A new
    document is centred on its content; a loaded one restores its saved view.
    """

    def __init__(self, document: TreeDocument | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(theme.WINDOW_TITLE)
        self.resize(theme.DEFAULT_WINDOW_WIDTH, theme.DEFAULT_WINDOW_HEIGHT)

        self._restore_view = document is not None
        doc = document if document is not None else TreeDocument.new()
        self.scene = TreeScene(parent=self)
        self.view = TreeView(self.scene, self)
        self.setCentralWidget(self.view)
        self.controller = Controller(doc, self.scene)

        view_menu = self.menuBar().addMenu("&View")
        self.fit_action = QAction("&Fit to Window", self)
        self.fit_action.setShortcut(QKeySequence("Ctrl+0"))
        self.fit_action.triggered.connect(self.view.fit_all)
        view_menu.addAction(self.fit_action)
        self.addAction(self.fit_action)

        # The view's resize anchor is the viewport centre, so the initial centre
        # survives the window being laid out and shown.
        self._apply_initial_view()

    def _apply_initial_view(self) -> None:
        if self._restore_view:
            self.view.apply_view_state(self.controller.document.view)
        else:
            self.view.centerOn(self.scene.content_rect().center())
