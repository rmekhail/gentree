"""Commands (the only way to mutate a ``TreeModel``) and the undo stack.

Every user action is a :class:`Command` pushed onto an :class:`UndoStack`.
``UndoStack.push/undo/redo`` call ``Command.execute``/``Command.undo``, whose
model primitives emit ``TreeModel.changed``; downstream pipeline stages
(layout, scene sync, autosave) subscribe to that event only.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque

from gentree.core.model import Event, TreeInvariantError, TreeModel, new_node_id

__all__ = [
    "DEFAULT_UNDO_LIMIT",
    "AddChildCommand",
    "Command",
    "RenameCommand",
    "UndoStack",
]

DEFAULT_UNDO_LIMIT = 200


class Command(ABC):
    """A reversible model mutation.

    ``execute`` must validate before mutating so that a raised exception leaves
    the model untouched. ``undo`` reverses exactly what the last ``execute`` did.
    ``execute`` is also used for redo and must be repeatable after ``undo``.
    """

    text: str = ""

    @abstractmethod
    def execute(self, model: TreeModel) -> None: ...

    @abstractmethod
    def undo(self, model: TreeModel) -> None: ...

    def is_noop(self, model: TreeModel) -> bool:
        """Return True if executing would not change the model."""
        return False


class AddChildCommand(Command):
    """Add a new leaf under ``parent_id`` (appended unless ``index`` is given).

    The new node's id is fixed at construction so redo recreates the same id.
    """

    text = "Add Child"

    def __init__(
        self,
        parent_id: str,
        name: str = "",
        index: int | None = None,
        node_id: str | None = None,
    ) -> None:
        self.parent_id = parent_id
        self.name = name
        self.index = index
        self.node_id = node_id if node_id is not None else new_node_id()
        self._applied_index: int | None = None

    def execute(self, model: TreeModel) -> None:
        self._applied_index = model.insert_node(self.parent_id, self.node_id, self.name, self.index)

    def undo(self, model: TreeModel) -> None:
        if self._applied_index is None:
            raise RuntimeError("AddChildCommand.undo called before execute")
        node = model.node(self.node_id)
        if node.children:
            raise TreeInvariantError("cannot undo Add Child: the node has children")
        model.remove_leaf(self.node_id)
        self._applied_index = None


class RenameCommand(Command):
    """Set a node's name verbatim (any Unicode, newlines allowed, no normalization)."""

    text = "Rename"

    def __init__(self, node_id: str, new_name: str) -> None:
        if not isinstance(new_name, str):
            raise TypeError(f"node name must be str, got {type(new_name).__name__}")
        self.node_id = node_id
        self.new_name = new_name
        self._old_name: str | None = None

    def is_noop(self, model: TreeModel) -> bool:
        # Exact code-point comparison: "é" and "é" are different names.
        return model.node(self.node_id).name == self.new_name

    def execute(self, model: TreeModel) -> None:
        self._old_name = model.set_name(self.node_id, self.new_name)

    def undo(self, model: TreeModel) -> None:
        if self._old_name is None:
            raise RuntimeError("RenameCommand.undo called before execute")
        model.set_name(self.node_id, self._old_name)
        self._old_name = None


class UndoStack:
    """Linear undo/redo history bound to one model, capped at ``limit`` entries.

    :attr:`changed` is emitted (with the stack) after every successful push,
    undo, redo or clear, i.e. whenever ``can_undo``/``can_redo`` or the
    action texts may have changed. It fires after the model's own
    ``changed`` notification (so after the pipeline has run).
    """

    def __init__(self, model: TreeModel, limit: int = DEFAULT_UNDO_LIMIT) -> None:
        if limit < 1:
            raise ValueError("undo limit must be at least 1")
        self._model = model
        self._limit = limit
        self._undo: deque[Command] = deque(maxlen=limit)
        self._redo: list[Command] = []
        self.changed: Event[UndoStack] = Event()

    @property
    def model(self) -> TreeModel:
        return self._model

    @property
    def limit(self) -> int:
        return self._limit

    def push(self, command: Command) -> bool:
        """Execute ``command`` and record it. Returns False (nothing recorded) for no-ops.

        If ``execute`` raises, the command is not recorded and the redo history
        is kept.
        """
        if command.is_noop(self._model):
            return False
        command.execute(self._model)
        self._undo.append(command)  # deque(maxlen) drops the oldest beyond the limit
        self._redo.clear()
        self.changed.emit(self)
        return True

    def can_undo(self) -> bool:
        return bool(self._undo)

    def can_redo(self) -> bool:
        return bool(self._redo)

    def undo(self) -> bool:
        """Undo the most recent command. Returns False if there is nothing to undo."""
        if not self._undo:
            return False
        command = self._undo.pop()
        try:
            command.undo(self._model)
        except Exception:
            self._undo.append(command)
            raise
        self._redo.append(command)
        self.changed.emit(self)
        return True

    def redo(self) -> bool:
        """Redo the most recently undone command. Returns False if nothing to redo."""
        if not self._redo:
            return False
        command = self._redo.pop()
        try:
            command.execute(self._model)
        except Exception:
            self._redo.append(command)
            raise
        self._undo.append(command)
        self.changed.emit(self)
        return True

    def clear(self) -> None:
        self._undo.clear()
        self._redo.clear()
        self.changed.emit(self)

    @property
    def undo_count(self) -> int:
        return len(self._undo)

    @property
    def redo_count(self) -> int:
        return len(self._redo)

    @property
    def undo_text(self) -> str:
        return self._undo[-1].text if self._undo else ""

    @property
    def redo_text(self) -> str:
        return self._redo[-1].text if self._redo else ""
