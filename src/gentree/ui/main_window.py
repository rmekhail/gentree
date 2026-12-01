"""Main application window: hosts the tree view, the view actions and the
autosave status indicator."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence
from PySide6.QtWidgets import QLabel, QMainWindow, QWidget

from gentree.controller import Controller
from gentree.core.persistence import FLUSH_TIMEOUT_S, AutosaveService, SaveEvent, SaveState
from gentree.core.schema import TreeDocument, TreeEncodeError
from gentree.ui import theme
from gentree.ui.tree_scene import TreeScene
from gentree.ui.tree_view import TreeView

NAME_ERROR_MESSAGE_MS = 8000
STATUS_SAVING = "Saving\u2026"
STATUS_SAVED = "Saved"
STATUS_FAILED = "Save failed"
STATUS_NOT_SAVED = "Autosave off"


class SaveStatusBridge(QObject):
    """Carries autosave events from the worker thread to the UI thread.

    A signal emitted on the worker thread reaches slots of objects living in
    the UI thread through a queued connection.
    """

    received = Signal(object)

    def post(self, event: SaveEvent) -> None:
        self.received.emit(event)


class MainWindow(QMainWindow):
    """Top-level window showing one document.

    With no ``document`` a new one (a single empty root) is created, centred
    and with its root in edit mode; a loaded one restores its saved view.
    With an ``autosave_path`` (and a writable document) every action is
    autosaved there; the status bar shows the save state.
    """

    def __init__(
        self,
        document: TreeDocument | None = None,
        parent: QWidget | None = None,
        autosave_path: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(theme.WINDOW_TITLE)
        self.resize(theme.DEFAULT_WINDOW_WIDTH, theme.DEFAULT_WINDOW_HEIGHT)

        self._restore_view = document is not None
        doc = document if document is not None else TreeDocument.new()
        self.scene = TreeScene(parent=self)
        self.view = TreeView(self.scene, self)
        self.setCentralWidget(self.view)
        self.save_status = QLabel(STATUS_NOT_SAVED, self)
        self.statusBar().addPermanentWidget(self.save_status)
        self._save_failed = False
        self._finished = False
        self._status_bridge = SaveStatusBridge(self)
        self._status_bridge.received.connect(self._on_save_event)
        autosave: AutosaveService | None = None
        if autosave_path is not None and not doc.read_only:
            autosave = AutosaveService(autosave_path, on_status=self._status_bridge.post)
            self.save_status.setText("")
        self.controller = Controller(
            doc, self.scene, autosave=autosave, view_state=self.view.view_state
        )

        view_menu = self.menuBar().addMenu("&View")
        self.fit_action = QAction("&Fit to Window", self)
        self.fit_action.setShortcut(QKeySequence("Ctrl+0"))
        self.fit_action.triggered.connect(self.view.fit_all)
        view_menu.addAction(self.fit_action)
        self.addAction(self.fit_action)

        self.scene.add_child_requested.connect(self.add_child)
        self.scene.edit_requested.connect(self.edit_node)
        self.scene.rename_requested.connect(self.rename_node)
        self.view.add_child_key.connect(self.add_child_to_selection)
        self.view.edit_key.connect(self.edit_selection)

        # The view's resize anchor is the viewport centre, so the initial centre
        # survives the window being laid out and shown.
        self._apply_initial_view()
        if document is None:
            # A new document starts with its (empty) root in edit mode.
            self.edit_node(self.controller.document.model.root_id)

    # --------------------------------------------------------------- actions
    def add_child(self, parent_id: str) -> str | None:
        """Add an empty child under ``parent_id``, select it, scroll to it, edit it.

        A name being edited is committed first.
        """
        if self.controller.document.read_only:
            return None
        self.scene.commit_edit()
        new_id = self.controller.add_child(parent_id)
        if new_id is None:
            return None
        self.scene.select_node(new_id)
        self.view.ensure_node_visible(new_id)
        self.edit_node(new_id)
        return new_id

    def add_child_to_selection(self) -> str | None:
        """Tab: add a child to the single selected node (nothing if none is selected)."""
        selected = self.scene.selected_node_id()
        if selected is None:
            return None
        return self.add_child(selected)

    def edit_node(self, node_id: str) -> None:
        """Select ``node_id`` and put it into edit mode (never for read-only documents)."""
        if self.controller.document.read_only:
            return
        self.scene.select_node(node_id)
        self.view.setFocus()
        self.scene.begin_edit(node_id)

    def edit_selection(self) -> None:
        """F2/Enter: edit the single selected node (nothing if none is selected)."""
        selected = self.scene.selected_node_id()
        if selected is not None:
            self.edit_node(selected)

    def rename_node(self, node_id: str, name: str) -> bool:
        """Commit an edited name through the controller (re-measure, relayout)."""
        try:
            return self.controller.rename(node_id, name)
        except TreeEncodeError as exc:
            self.statusBar().showMessage(f"Name not changed: {exc}", NAME_ERROR_MESSAGE_MS)
            return False

    # ------------------------------------------------------------- autosave
    def _on_save_event(self, event: SaveEvent) -> None:
        if event.state == SaveState.SAVED:
            self._save_failed = False
            self.save_status.setText(STATUS_SAVED)
            self.save_status.setToolTip(str(event.path))
        elif event.state == SaveState.FAILED:
            self._save_failed = True
            self.save_status.setText(STATUS_FAILED)
            self.save_status.setToolTip(event.error or "")
        elif not self._save_failed:
            # A failure stays visible until a later save succeeds.
            self.save_status.setText(STATUS_SAVING)

    def finish(self, timeout: float = FLUSH_TIMEOUT_S) -> bool:
        """Commit an open edit, then flush autosave (at most ``timeout`` s). Idempotent."""
        if self._finished:
            return True
        self._finished = True
        # Order matters: the commit's save request must be part of the flush.
        self.scene.commit_edit()
        return self.controller.shutdown(timeout)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt override
        # Closing is the last focus loss: commit an open edit, then flush to disk.
        self.finish()
        super().closeEvent(event)

    def _apply_initial_view(self) -> None:
        if self._restore_view:
            self.view.apply_view_state(self.controller.document.view)
        else:
            self.view.centerOn(self.scene.content_rect().center())
