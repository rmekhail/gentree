"""Application controller: owns the document and drives the single pipeline.

Pipeline (CLAUDE.md rule 1)::

    Command.execute -> TreeModel.changed -> LayoutEngine.compute
        -> TreeScene.sync (redraw) -> AutosaveService.request_save(snapshot)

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

from gentree.core import layout
from gentree.core.commands import AddChildCommand, Command, RenameCommand, UndoStack
from gentree.core.layout import DEFAULT_CONFIG, LayoutConfig, Position
from gentree.core.model import TreeChange
from gentree.core.schema import TreeDocument, check_encodable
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
    ) -> None:
        self._scene = scene
        self._config = config
        self._document = document
        self._undo = UndoStack(document.model)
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

    def rename(self, node_id: str, name: str) -> bool:
        """User action *Rename*: set ``node_id``'s name to ``name`` verbatim.

        Returns False if nothing changed (same name: no pipeline run, no undo
        entry) or the document is read-only. Raises
        :class:`~gentree.core.schema.TreeEncodeError` without touching the model
        if ``name`` could not be saved (lone surrogates).
        """
        check_encodable(name)
        return self.push(RenameCommand(node_id, name))

    def set_document(self, document: TreeDocument) -> None:
        """Replace the current document (fresh undo history) and redraw it."""
        self._document.model.changed.disconnect(self._on_model_changed)
        self._document = document
        self._undo = UndoStack(document.model)
        document.model.changed.connect(self._on_model_changed)
        self._run_pipeline(save=False)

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
        """AUTOSAVE HOOK (M7): ``AutosaveService.request_save(dump_document(doc))`` goes here.

        Intentionally a no-op until M7; this is the only place a save may be requested.
        """
