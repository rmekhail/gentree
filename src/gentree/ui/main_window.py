"""Main application window: hosts the tree view, the File and View menus, the
autosave status indicator and the document's lock file.

File management (M8): New, Open, Save As, Save, Open Recent. Every switch of
document commits an open edit, flushes the old autosave, releases the old lock
and gives the new document a fresh undo history and its own autosave session.
A file whose ``<file>.lock`` is held by another instance opens read-only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from PySide6.QtCore import QLockFile, QObject, Signal
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence
from PySide6.QtWidgets import (
    QFileDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QWidget,
)

from gentree.controller import Controller
from gentree.core.codec import FILE_EXTENSION
from gentree.core.persistence import (
    FLUSH_TIMEOUT_S,
    AutosaveService,
    Preferences,
    RecentFiles,
    SaveEvent,
    SaveState,
    ensure_directory,
    lock_path_for,
    read_document,
    remove_file,
    same_file,
)
from gentree.core.schema import InvalidTreeFile, TreeDocument, TreeEncodeError, ViewState
from gentree.ui import theme
from gentree.ui.node_item import REDO_ALT_SHORTCUT
from gentree.ui.tree_scene import TreeScene
from gentree.ui.tree_view import TreeView

NAME_ERROR_MESSAGE_MS = 8000
STATUS_SAVING = "Saving\u2026"
STATUS_SAVED = "Saved"
STATUS_FAILED = "Save failed"
STATUS_NOT_SAVED = "Autosave off"
FILE_FILTER: Final = f"Gentree trees (*{FILE_EXTENSION})"
READ_ONLY_LOCKED: Final = "Read-only: this tree is open in another Gentree window"
READ_ONLY_NEWER: Final = "Read-only: this tree was made by a newer version of Gentree"
READ_ONLY_NO_ACCESS: Final = "Read-only: this folder cannot be written to"
READ_ONLY_TITLE_SUFFIX: Final = " [Read-only]"
OLD_SAVE_PROBLEM_MESSAGE_MS: Final = 15000
VIEW_CENTER_TOLERANCE: Final = 1.0  # scene units: smaller pans are not worth a save
VIEW_ZOOM_TOLERANCE: Final = 1e-6


def views_differ(a: ViewState, b: ViewState) -> bool:
    return (
        abs(a.zoom - b.zoom) > VIEW_ZOOM_TOLERANCE * max(1.0, abs(a.zoom))
        or abs(a.center_x - b.center_x) > VIEW_CENTER_TOLERANCE
        or abs(a.center_y - b.center_y) > VIEW_CENTER_TOLERANCE
    )


class FileDialogs:
    """The modal dialogs used by file actions. Tests replace this object."""

    def open_path(self, parent: QWidget, start: Path | None) -> Path | None:
        name, _ = QFileDialog.getOpenFileName(
            parent, "Open Tree", str(start) if start else "", FILE_FILTER
        )
        return Path(name) if name else None

    def save_path(self, parent: QWidget, suggested: Path | None) -> Path | None:
        name, _ = QFileDialog.getSaveFileName(
            parent, "Save Tree As", str(suggested) if suggested else "", FILE_FILTER
        )
        return Path(name) if name else None

    def error(self, parent: QWidget, title: str, text: str) -> None:
        QMessageBox.critical(parent, title, text)

    def warning(self, parent: QWidget, title: str, text: str) -> None:
        QMessageBox.warning(parent, title, text)

    def confirm(self, parent: QWidget, title: str, text: str) -> bool:
        answer = QMessageBox.question(parent, title, text)
        return answer == QMessageBox.StandardButton.Yes


def try_lock(path: Path) -> tuple[QLockFile | None, str | None]:
    """Take ``<path>.lock``. Returns ``(lock, None)`` or ``(None, read-only reason)``.

    Age-based staleness is disabled (``setStaleLockTime(0)``): a lock is only
    stale when the process that wrote it is gone, which QLockFile detects from
    the PID/host recorded in the file, so a crashed instance never blocks.
    """
    try:
        ensure_directory(path.parent)
    except OSError:
        return None, READ_ONLY_NO_ACCESS
    lock = QLockFile(str(lock_path_for(path)))
    lock.setStaleLockTime(0)
    if lock.tryLock(0):
        return lock, None
    if lock.error() == QLockFile.LockError.LockFailedError:
        return None, READ_ONLY_LOCKED
    return None, READ_ONLY_NO_ACCESS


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
    ``autosave_path`` is the file the document lives in: its lock is taken
    and, for a writable document, every action is autosaved there (the status
    bar shows the save state). ``untitled_path`` is where untitled documents
    live (New); ``recent`` is the recent files list; ``dialogs`` provides the
    modal dialogs.
    """

    def __init__(
        self,
        document: TreeDocument | None = None,
        parent: QWidget | None = None,
        autosave_path: Path | None = None,
        *,
        untitled_path: Path | None = None,
        recent: RecentFiles | None = None,
        dialogs: FileDialogs | None = None,
        preferences: Preferences | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(theme.WINDOW_TITLE)
        self.resize(theme.DEFAULT_WINDOW_WIDTH, theme.DEFAULT_WINDOW_HEIGHT)

        self._restore_view = document is not None
        doc = document if document is not None else TreeDocument.new()
        self.untitled_path = untitled_path
        self.recent = recent if recent is not None else RecentFiles(None)
        self.dialogs = dialogs if dialogs is not None else FileDialogs()
        self.preferences = preferences if preferences is not None else Preferences(None)
        self._on_disk = document is not None  # a passed-in document was read from its file
        self.file_path: Path | None = None
        self.read_only_reason: str | None = None
        self.last_switch_problem: str | None = None
        self._lock: QLockFile | None = None
        self.scene = TreeScene(parent=self)
        self.view = TreeView(self.scene, self)
        self.setCentralWidget(self.view)
        self.read_only_label = QLabel("", self)
        self.read_only_label.setVisible(False)
        self.statusBar().addPermanentWidget(self.read_only_label)
        self.save_status = QLabel(STATUS_NOT_SAVED, self)
        self.statusBar().addPermanentWidget(self.save_status)
        self._save_failed = False
        self._finished = False
        self._status_bridge = SaveStatusBridge(self)
        self._status_bridge.received.connect(self._on_save_event)
        autosave = self._prepare(doc, autosave_path)
        self.controller = Controller(
            doc, self.scene, autosave=autosave, view_state=self.view.view_state
        )
        self._build_file_menu()
        self._build_edit_menu()

        view_menu = self.menuBar().addMenu("&View")
        self.fit_action = QAction("&Fit to Window", self)
        self.fit_action.setShortcut(QKeySequence("Ctrl+0"))
        self.fit_action.triggered.connect(lambda _checked=False: self.view.fit_all())
        view_menu.addAction(self.fit_action)
        self.addAction(self.fit_action)
        self.animate_action = QAction("&Animate Changes", self)
        self.animate_action.setCheckable(True)
        self.animate_action.setChecked(self.preferences.animations)
        self.scene.animations_enabled = self.preferences.animations
        self.animate_action.toggled.connect(self.set_animations_enabled)
        view_menu.addAction(self.animate_action)

        self.scene.add_child_requested.connect(self.add_child)
        self.scene.edit_requested.connect(self.edit_node)
        self.scene.rename_requested.connect(self.rename_node)
        self.view.add_child_key.connect(self.add_child_to_selection)
        self.view.edit_key.connect(self.edit_selection)
        self.view.view_changed_by_user.connect(self._on_view_touched)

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
        service = self.controller.autosave if hasattr(self, "controller") else None
        if service is None or event.path != service.path:
            return  # a late event from a previous document's service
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
        """Commit an open edit, flush autosave (at most ``timeout`` s), release the lock.

        Idempotent.
        """
        if self._finished:
            return True
        self._finished = True
        # Order matters: the commit's save request must be part of the flush.
        self.scene.commit_edit()
        self._save_view_if_changed()
        done = self.controller.shutdown(timeout)
        self._release_lock()
        return done

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt override
        # Closing is the last focus loss: commit an open edit, then flush to disk.
        self.finish()
        super().closeEvent(event)

    # ------------------------------------------------------- file management
    @property
    def is_untitled(self) -> bool:
        return self.file_path is None or self.file_path == self.untitled_path

    @property
    def holds_lock(self) -> bool:
        return self._lock is not None

    def _build_file_menu(self) -> None:
        menu = self.menuBar().addMenu("&File")
        self.new_action = QAction("&New", self)
        self.new_action.setShortcut(QKeySequence.StandardKey.New)
        self.new_action.triggered.connect(lambda _checked=False: self.new_document())
        self.open_action = QAction("&Open\u2026", self)
        self.open_action.setShortcut(QKeySequence.StandardKey.Open)
        self.open_action.triggered.connect(lambda _checked=False: self.open_document())
        self.recent_menu = QMenu("Open &Recent", self)
        self.recent_menu.aboutToShow.connect(self.rebuild_recent_menu)
        self.save_action = QAction("&Save", self)
        self.save_action.setShortcut(QKeySequence.StandardKey.Save)
        self.save_action.triggered.connect(lambda _checked=False: self.save())
        self.save_as_action = QAction("Save &As\u2026", self)
        self.save_as_action.setShortcut(QKeySequence("Ctrl+Shift+S"))
        self.save_as_action.triggered.connect(lambda _checked=False: self.save_as())
        menu.addAction(self.new_action)
        menu.addAction(self.open_action)
        menu.addMenu(self.recent_menu)
        menu.addSeparator()
        menu.addAction(self.save_action)
        menu.addAction(self.save_as_action)
        for action in (self.new_action, self.open_action, self.save_action, self.save_as_action):
            self.addAction(action)
        self.rebuild_recent_menu()

    def rebuild_recent_menu(self) -> None:
        """Refill Open Recent (entries whose file is gone are pruned)."""
        self.recent_menu.clear()
        paths = self.recent.prune()
        for i, path in enumerate(paths, start=1):
            action = self.recent_menu.addAction(f"&{i} {path.name}")
            action.setToolTip(str(path))
            action.setData(str(path))
            action.triggered.connect(lambda _checked=False, p=path: self.open_document(p))
        if paths:
            self.recent_menu.addSeparator()
        clear = self.recent_menu.addAction("Clear List")
        clear.setEnabled(bool(paths))
        clear.triggered.connect(lambda _checked=False: self._clear_recent())

    def _clear_recent(self) -> None:
        self.recent.clear()
        self.rebuild_recent_menu()

    def _prepare(self, doc: TreeDocument, path: Path | None) -> AutosaveService | None:
        """Lock ``path`` for ``doc`` and create its autosave service (None if read-only)."""
        self._release_lock()
        self.file_path = path
        reason: str | None = None
        if doc.read_only:
            reason = READ_ONLY_NEWER  # newer file version (schema); no lock is taken
        elif path is not None:
            self._lock, reason = try_lock(path)
            if reason is not None:
                doc.read_only = True
        self.read_only_reason = reason
        self._save_failed = False
        service: AutosaveService | None = None
        if path is not None and not doc.read_only:
            service = AutosaveService(path, on_status=self._status_bridge.post)
        self.save_status.setText("" if service is not None else STATUS_NOT_SAVED)
        self.save_status.setToolTip("")
        self._update_document_indicators(doc)
        return service

    def _update_document_indicators(self, doc: TreeDocument) -> None:
        reason = self.read_only_reason
        self.read_only_label.setText(reason or "")
        self.read_only_label.setVisible(reason is not None)
        title = theme.WINDOW_TITLE
        if not self.is_untitled and self.file_path is not None:
            title = f"{self.file_path.name} \u2014 {theme.WINDOW_TITLE}"
        if doc.read_only:
            title += READ_ONLY_TITLE_SUFFIX
        self.setWindowTitle(title)

    def _release_lock(self) -> None:
        if self._lock is not None:
            self._lock.unlock()
            self._lock = None

    def _switch_to(self, doc: TreeDocument, path: Path | None, fresh: bool) -> None:
        """Show ``doc`` (stored at ``path``): commit, flush, unlock, then attach."""
        self.scene.commit_edit()
        self._save_view_if_changed()
        old_service = self.controller.autosave
        flushed = self.controller.shutdown()  # flush the old document's autosave
        old_problem = self._final_save_problem(old_service, flushed)
        self._release_lock()
        service = self._prepare(doc, path)
        self.scene.clearSelection()
        self.controller.set_document(doc, autosave=service)
        self._on_disk = not fresh
        self._restore_view = not fresh
        self._apply_initial_view()
        if fresh:
            self.edit_node(doc.model.root_id)
        if old_problem is not None:
            # The new document's indicator starts clean, so say it explicitly.
            self.statusBar().showMessage(old_problem, OLD_SAVE_PROBLEM_MESSAGE_MS)
            self.last_switch_problem = old_problem

    @staticmethod
    def _final_save_problem(service: AutosaveService | None, flushed: bool) -> str | None:
        """A message if the last save of a document being left did not succeed."""
        if service is None:
            return None
        name = service.path.name
        if not flushed:
            return f"{name} may not be fully saved: saving did not finish in time"
        event = service.last_event
        if event is not None and event.state == SaveState.FAILED:
            return f"Could not save {name}: {event.error}"
        return None

    def _is_blank(self) -> bool:
        model = self.controller.document.model
        return len(model) == 1 and model.root.name == ""

    def new_document(self) -> bool:
        """File > New: a blank untitled tree (written to the untitled file at once).

        Discarding a non-blank untitled tree asks first; the discarded content
        survives once in ``untitled.gtree.bak``.
        """
        self.scene.commit_edit()
        if (
            self.is_untitled
            and not self.controller.document.read_only
            and not self._is_blank()
            and not self.dialogs.confirm(
                self, "New Tree", "Discard the current untitled tree and start a new one?"
            )
        ):
            return False
        self._switch_to(TreeDocument.new(), self.untitled_path, fresh=True)
        self._on_disk = self.controller.save_now()  # the untitled file holds the blank tree
        return True

    def open_document(self, path: Path | None = None) -> bool:
        """File > Open (or a recent file). Errors leave the current document untouched."""
        if path is None:
            start = self.file_path.parent if self.file_path and not self.is_untitled else None
            path = self.dialogs.open_path(self, start)
            if path is None:
                return False
        path = Path(path)
        if self.file_path is not None and same_file(path, self.file_path):
            return True  # already open here (also a case/symlink variant of its path)
        try:
            doc = read_document(path)
        except FileNotFoundError:
            self.recent.remove(path)
            self.dialogs.error(self, "Open Tree", f"The file {path} does not exist.")
            return False
        except PermissionError:
            self.dialogs.error(self, "Open Tree", f"You do not have permission to read {path}.")
            return False
        except OSError as exc:
            self.dialogs.error(self, "Open Tree", f"Could not read {path}: {exc.strerror or exc}")
            return False
        except InvalidTreeFile as exc:
            self.dialogs.error(self, "Open Tree", f"Could not open {path.name}: {exc}")
            return False
        self._switch_to(doc, path, fresh=False)
        self.recent.add(path)
        if self.read_only_reason is not None:
            self.dialogs.warning(self, "Opened Read-only", self.read_only_reason)
        return True

    def save(self) -> bool:
        """File > Save (Ctrl+S): everything is autosaved, so this writes now and
        confirms; untitled or read-only trees go to Save As."""
        if self.is_untitled or self.controller.document.read_only:
            return self.save_as()
        self.scene.commit_edit()
        return self._write_now()

    def _write_now(self) -> bool:
        """Write the current (writable, named) document now and confirm."""
        ok = self.controller.save_now()
        if ok:
            self.statusBar().showMessage("All changes saved", NAME_ERROR_MESSAGE_MS)
        return ok

    def save_as(self, path: Path | None = None) -> bool:
        """File > Save As: write the tree to a new file and keep autosaving there."""
        if self.read_only_reason == READ_ONLY_NEWER:
            self.dialogs.error(
                self,
                "Save As",
                "This tree was made by a newer version of Gentree and cannot be saved "
                "by this version.",
            )
            return False
        if path is None:
            suggested = None if self.is_untitled else self.file_path
            path = self.dialogs.save_path(self, suggested)
            if path is None:
                return False
        path = Path(path)
        if path.suffix != FILE_EXTENSION:
            path = path.with_name(path.name + FILE_EXTENSION)
        self.scene.commit_edit()
        doc = self.controller.document
        if self.file_path is not None and same_file(path, self.file_path):
            # Never re-enter save()/save_as(): at most one dialog per user action.
            if self.is_untitled:
                self.dialogs.error(
                    self,
                    "Save As",
                    "That is where untitled trees are kept. Choose a different location.",
                )
                return False
            if doc.read_only:
                self.dialogs.error(
                    self,
                    "Save As",
                    f"{path.name} is read-only here. Choose a different location.",
                )
                return False
            return self._write_now()
        lock, reason = try_lock(path)
        if lock is None:
            self.dialogs.error(self, "Save As", f"Cannot save to {path.name}. {reason}.")
            return False
        was_read_only, old_title = doc.read_only, doc.title
        doc.read_only = False
        doc.title = path.stem
        service = AutosaveService(path, on_status=self._status_bridge.post)
        if not self.controller.move_autosave(service):
            lock.unlock()
            doc.read_only, doc.title = was_read_only, old_title
            error = service.last_event.error if service.last_event else None
            self.dialogs.error(self, "Save As", f"Could not save {path.name}: {error}")
            return False
        # Only the instance that owns the untitled file (holds its lock) clears it;
        # a read-only second instance must not delete the other instance's work.
        old_untitled = self.is_untitled and self.file_path is not None and self.holds_lock
        old_path = self.file_path
        self._release_lock()
        self._lock = lock
        self.file_path = path
        self.read_only_reason = None
        self._on_disk = True
        if old_untitled and old_path is not None:
            remove_file(old_path)  # the next launch starts a fresh untitled tree
        self.recent.add(path)
        self._update_document_indicators(doc)
        return True

    # ------------------------------------------------------------ undo/redo
    def _build_edit_menu(self) -> None:
        menu = self.menuBar().addMenu("&Edit")
        self.undo_action = QAction("&Undo", self)
        self.undo_action.setShortcut(QKeySequence.StandardKey.Undo)
        self.undo_action.triggered.connect(lambda _checked=False: self.undo())
        self.redo_action = QAction("&Redo", self)
        self.redo_action.setShortcuts(
            [QKeySequence("Ctrl+Shift+Z"), QKeySequence(REDO_ALT_SHORTCUT)]
        )
        self.redo_action.triggered.connect(lambda _checked=False: self.redo())
        menu.addAction(self.undo_action)
        menu.addAction(self.redo_action)
        self.addAction(self.undo_action)
        self.addAction(self.redo_action)
        self.controller.history_changed.connect(lambda _c: self.update_history_actions())
        self.scene.editing_changed.connect(self.update_history_actions)
        self.update_history_actions()

    def update_history_actions(self) -> None:
        """Enable Undo/Redo and name the command they act on (disabled when read-only)."""
        c = self.controller
        # While a changed name is being edited, Undo commits it (a Rename) and
        # undoes that, i.e. reverts the typing.
        editing = self.scene.edit_has_changes() and not c.document.read_only
        self.undo_action.setEnabled(c.can_undo() or editing)
        self.redo_action.setEnabled(c.can_redo())
        if editing:
            self.undo_action.setText("&Undo Rename")
        else:
            self.undo_action.setText(f"&Undo {c.undo_text}" if c.can_undo() else "&Undo")
        self.redo_action.setText(f"&Redo {c.redo_text}" if c.can_redo() else "&Redo")

    def undo(self) -> bool:
        """Edit > Undo: commit an open edit first, then undo through the pipeline."""
        self.scene.commit_edit()
        return self.controller.undo()

    def redo(self) -> bool:
        """Edit > Redo: commit an open edit first, then redo through the pipeline."""
        self.scene.commit_edit()
        return self.controller.redo()

    # ------------------------------------------------------------ view prefs
    def set_animations_enabled(self, enabled: bool) -> None:
        """View > Animate Changes: toggle the Add Child move animation (persisted)."""
        self.scene.animations_enabled = enabled
        if not enabled:
            self.scene.finish_animation()
        self.preferences.animations = enabled
        if self.animate_action.isChecked() != enabled:
            self.animate_action.setChecked(enabled)

    def _save_view_if_changed(self) -> bool:
        """Before leaving a document: if only the viewport changed since the last
        save, write it once (never creates a file that does not exist yet)."""
        service = self.controller.autosave
        doc = self.controller.document
        if service is None or doc.read_only:
            return False
        if not self._on_disk:
            service.flush()
            if service.saves_written == 0:
                return False
        if not self._view_touched:
            return False  # only user zoom/pan/fit counts, never layout or clamping
        if not views_differ(self._reference_view(), self.view.view_state()):
            return False
        return self.controller.save_now()

    def _apply_initial_view(self) -> None:
        if self._restore_view:
            self.view.apply_view_state(self.controller.document.view)
        else:
            self.view.centerOn(self.scene.content_rect().center())
        self._record_view_baseline()

    def _record_view_baseline(self) -> None:
        """Remember the view as actually applied (a stored zoom/centre may have been
        clamped), so an untouched document is never rewritten on close."""
        self._view_baseline = self.view.view_state()
        self._baseline_modified = self.controller.document.modified
        self._view_touched = False

    def _on_view_touched(self) -> None:
        self._view_touched = True

    def _reference_view(self) -> ViewState:
        """The view the file on disk corresponds to."""
        doc = self.controller.document
        if doc.modified != self._baseline_modified:
            return doc.view  # saved since: stamped from the real view at that save
        return self._view_baseline
