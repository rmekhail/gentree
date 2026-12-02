"""Application controller: owns the document and drives the single pipeline.

Pipeline (CLAUDE.md rule 1)::

    Command.execute -> TreeModel.changed -> LayoutEngine.compute
        -> TreeScene.sync (redraw) -> AutosaveService.request_save(snapshot)

The snapshot is taken here on the UI thread (``dump_document``); the
:class:`~gentree.core.persistence.AutosaveService` encodes and writes it on its
worker thread. Without an autosave service (tests, previews) nothing is saved.

:meth:`Controller.push` is the only entry point for user actions. The model
emits ``changed`` from inside the command; :meth:`Controller._on_model_changed`
is the single subscriber that runs the remaining stages. Nothing else may call
``compute``/``sync``/save.

Stage errors are isolated: an exception raised by layout, scene sync or save
is logged and recorded in :attr:`Controller.last_error` but never propagates
back into the model's ``changed`` emission, so a command that mutated the
model is always recorded on the undo stack and the model stays consistent.
The next successful pipeline run brings the scene back in line.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from gentree.core import layout
from gentree.core.commands import AddChildCommand, Command, RenameCommand, UndoStack
from gentree.core.layout import DEFAULT_CONFIG, LayoutConfig, Position
from gentree.core.model import Event, TreeChange
from gentree.core.persistence import FLUSH_TIMEOUT_S, AutosaveService, SaveState
from gentree.core.schema import (
    TreeDocument,
    TreeEncodeError,
    ViewState,
    check_encodable,
    dump_document,
    utc_now_iso,
)
from gentree.ui.tree_scene import TreeScene

__all__ = ["Controller"]

log = logging.getLogger(__name__)


class Controller:
    """Binds one :class:`TreeDocument` to a :class:`TreeScene` through the pipeline."""

    def __init__(
        self,
        document: TreeDocument,
        scene: TreeScene,
        config: LayoutConfig = DEFAULT_CONFIG,
        autosave: AutosaveService | None = None,
        view_state: Callable[[], ViewState] | None = None,
    ) -> None:
        self._scene = scene
        self._config = config
        self._autosave = autosave
        self._view_state = view_state
        self._document = document
        self._undo = UndoStack(document.model)
        self.history_changed: Event[Controller] = Event()
        """Emitted whenever undo/redo availability or texts may have changed."""
        self._undo.changed.connect(self._on_history_changed)
        self.last_error: BaseException | None = None
        self.pipeline_runs = 0
        document.model.changed.connect(self._on_model_changed)
        self._run_pipeline(save=False)

    # ------------------------------------------------------------- accessors
    @property
    def document(self) -> TreeDocument:
        return self._document

    @property
    def scene(self) -> TreeScene:
        return self._scene

    @property
    def undo_stack(self) -> UndoStack:
        return self._undo

    @property
    def config(self) -> LayoutConfig:
        return self._config

    @property
    def autosave(self) -> AutosaveService | None:
        return self._autosave

    def shutdown(self, timeout: float = FLUSH_TIMEOUT_S) -> bool:
        """Flush pending autosaves (at most ``timeout`` s) and stop the worker."""
        if self._autosave is None:
            return True
        return self._autosave.close(timeout)

    # --------------------------------------------------------------- actions
    def push(self, command: Command) -> bool:
        """Execute a user action through the undo stack (and thus the pipeline)."""
        if self._document.read_only:
            return False
        return self._undo.push(command)

    def add_child(self, parent_id: str) -> str | None:
        """User action *Add Child*: append an empty child to ``parent_id``.

        Runs through :meth:`push` like any other action; existing boxes animate
        to their new places (cosmetic only). Returns the new node's id, or None
        if the action was refused (read-only document).
        """
        command = AddChildCommand(parent_id)
        with self._scene.animate_moves():
            ok = self.push(command)
        return command.node_id if ok else None

    def can_undo(self) -> bool:
        return not self._document.read_only and self._undo.can_undo()

    def can_redo(self) -> bool:
        return not self._document.read_only and self._undo.can_redo()

    @property
    def undo_text(self) -> str:
        """Name of the command Undo would revert ("" if none)."""
        return self._undo.undo_text

    @property
    def redo_text(self) -> str:
        """Name of the command Redo would reapply ("" if none)."""
        return self._undo.redo_text

    def undo(self) -> bool:
        """User action *Undo*: through the undo stack, so the full pipeline runs."""
        if self._document.read_only:
            return False
        return self._undo.undo()

    def redo(self) -> bool:
        """User action *Redo*: through the undo stack, so the full pipeline runs."""
        if self._document.read_only:
            return False
        return self._undo.redo()

    def _on_history_changed(self, _stack: UndoStack) -> None:
        self.history_changed.emit(self)

    def rename(self, node_id: str, name: str) -> bool:
        """User action *Rename*: set ``node_id``'s name to ``name`` verbatim.

        Returns False if nothing changed (same name: no pipeline run, no undo
        entry) or the document is read-only. Raises
        :class:`~gentree.core.schema.TreeEncodeError` without touching the model
        if ``name`` could not be saved (lone surrogates).
        """
        check_encodable(name)
        return self.push(RenameCommand(node_id, name))

    def set_document(self, document: TreeDocument, autosave: AutosaveService | None = None) -> None:
        """Replace the current document (fresh undo history) and redraw it.

        The previous autosave service (if different) is flushed and stopped;
        ``autosave`` becomes the new document's save target (None: no autosave).
        Switching does not save.
        """
        if self._autosave is not None and self._autosave is not autosave:
            self._autosave.close(FLUSH_TIMEOUT_S)
        self._autosave = autosave
        self._document.model.changed.disconnect(self._on_model_changed)
        self._undo.changed.disconnect(self._on_history_changed)
        self._document = document
        self._undo = UndoStack(document.model)
        self._undo.changed.connect(self._on_history_changed)
        document.model.changed.connect(self._on_model_changed)
        self._run_pipeline(save=False)
        self.history_changed.emit(self)

    def save_now(self, timeout: float = FLUSH_TIMEOUT_S) -> bool:
        """Request a save of the current state and wait for it. True if it was written."""
        if self._autosave is None or self._document.read_only:
            return False
        self._run_pipeline(save=True)  # the single pipeline ends in the save request
        if not self._autosave.flush(timeout):
            return False
        event = self._autosave.last_event
        return event is not None and event.state == SaveState.SAVED

    def move_autosave(self, autosave: AutosaveService, timeout: float = FLUSH_TIMEOUT_S) -> bool:
        """Save As: write the document through ``autosave`` and keep saving there.

        On success the old service is flushed and stopped and True is returned.
        On failure ``autosave`` is stopped, the old service stays in charge and
        False is returned. The document and its undo history are kept.
        """
        old = self._autosave
        self._autosave = autosave
        if not self.save_now(timeout):
            autosave.close(timeout)
            self._autosave = old
            return False
        if old is not None:
            old.close(timeout)
        return True

    # -------------------------------------------------------------- pipeline
    def _on_model_changed(self, change: TreeChange) -> None:
        self._run_pipeline(save=True)

    def _run_pipeline(self, save: bool) -> None:
        self.pipeline_runs += 1
        try:
            model = self._document.model
            sizes = self._scene.measure(model)
            positions = layout.compute(model, sizes, self._config)
            self._store_geometry(positions, sizes)
            self._scene.sync(model, positions)
            if save:
                self._request_save()
        except Exception as exc:  # isolate: never break the command that triggered us
            self.last_error = exc
            log.exception("pipeline stage failed")
        else:
            self.last_error = None

    def _store_geometry(
        self, positions: dict[str, Position], sizes: dict[str, tuple[float, float]]
    ) -> None:
        """Fill the nodes' runtime-only geometry caches (never persisted)."""
        model = self._document.model
        for nid, (x, y) in positions.items():
            node = model.node(nid)
            node.x, node.y = x, y
            node.w, node.h = sizes[nid]

    def _request_save(self) -> None:
        """Last pipeline stage: snapshot on this (UI) thread, hand it to the autosave worker.

        This is the only place a save is requested. ``modified`` and the current
        viewport are stamped into the document first. A snapshot that cannot be
        encoded is reported as a failed save (the model is left untouched).
        """
        if self._autosave is None:
            return
        doc = self._document
        doc.modified = utc_now_iso()
        if self._view_state is not None:
            doc.view = self._view_state()
        try:
            snapshot = dump_document(doc)
        except TreeEncodeError as exc:
            log.warning("cannot save: %s", exc)
            self._autosave.report_failure(str(exc))
            return
        self._autosave.request_save(snapshot)
