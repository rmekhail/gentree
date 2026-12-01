"""Tree data model: a strictly single-parent rooted tree of named nodes.

The model is Qt-free. State changes are performed only by ``Command`` objects
(see :mod:`gentree.core.commands`) through the low-level primitives
:meth:`TreeModel.insert_node`, :meth:`TreeModel.remove_leaf` and
:meth:`TreeModel.set_name`. Each primitive emits exactly one
:class:`TreeChange` on :attr:`TreeModel.changed`, which is the entry point of
the single pipeline (layout -> scene sync -> autosave).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Generic, TypeVar

__all__ = [
    "ChangeKind",
    "Event",
    "Node",
    "NodeNotFoundError",
    "TreeChange",
    "TreeInvariantError",
    "TreeModel",
    "new_node_id",
]


class TreeInvariantError(ValueError):
    """Raised when an operation or input would violate a tree invariant."""


class NodeNotFoundError(KeyError):
    """Raised when a node id is not present in the model."""

    def __str__(self) -> str:
        return f"node not found: {self.args[0]!r}" if self.args else "node not found"


def new_node_id() -> str:
    """Return a fresh node id (uuid4, canonical lowercase hex form)."""
    return str(uuid.uuid4())


@dataclass
class Node:
    """One person in the tree.

    ``x, y, w, h`` are runtime-only geometry caches filled by the UI/layout;
    they are never persisted and are excluded from equality.
    """

    id: str
    name: str = ""
    parent_id: str | None = None
    children: list[str] = field(default_factory=list)
    x: float = field(default=0.0, compare=False, repr=False)
    y: float = field(default=0.0, compare=False, repr=False)
    w: float = field(default=0.0, compare=False, repr=False)
    h: float = field(default=0.0, compare=False, repr=False)

    @property
    def is_root(self) -> bool:
        return self.parent_id is None


class ChangeKind(StrEnum):
    ADDED = "added"
    REMOVED = "removed"
    RENAMED = "renamed"


@dataclass(frozen=True)
class TreeChange:
    """Description of a single model mutation, emitted on ``TreeModel.changed``.

    ``node_id`` is the affected node; ``parent_id`` is its parent (``None`` for
    the root); ``index`` is its position among the parent's children for
    ``ADDED``/``REMOVED`` changes (``None`` for ``RENAMED``).
    """

    kind: ChangeKind
    node_id: str
    parent_id: str | None
    index: int | None = None


T = TypeVar("T")


class Event(Generic[T]):
    """Minimal synchronous observer list (Qt-free signal)."""

    def __init__(self) -> None:
        self._observers: list[Callable[[T], None]] = []

    def connect(self, observer: Callable[[T], None]) -> None:
        if observer not in self._observers:
            self._observers.append(observer)

    def disconnect(self, observer: Callable[[T], None]) -> None:
        try:
            self._observers.remove(observer)
        except ValueError:
            raise ValueError("observer is not connected") from None

    def emit(self, payload: T) -> None:
        # Iterate over a copy so observers may (dis)connect during emission.
        for observer in list(self._observers):
            observer(payload)

    def __len__(self) -> int:
        return len(self._observers)


def _check_name(name: object) -> str:
    if not isinstance(name, str):
        raise TypeError(f"node name must be str, got {type(name).__name__}")
    return name


class TreeModel:
    """A rooted tree. Construct with no arguments for a new document (one empty root)."""

    def __init__(self, root_id: str | None = None) -> None:
        rid = root_id if root_id is not None else new_node_id()
        self._nodes: dict[str, Node] = {rid: Node(id=rid)}
        self._root_id = rid
        self.changed: Event[TreeChange] = Event()

    # ------------------------------------------------------------------ build
    @classmethod
    def from_nodes(cls, nodes: Iterable[Node]) -> TreeModel:
        """Build a validated model from complete nodes (``children`` lists filled).

        Input nodes are copied. Raises :class:`TreeInvariantError` if the nodes
        do not form exactly one valid rooted tree; nothing is partially built.
        """
        copied: dict[str, Node] = {}
        for n in nodes:
            if not isinstance(n.id, str) or not n.id:
                raise TreeInvariantError(f"invalid node id: {n.id!r}")
            if n.id in copied:
                raise TreeInvariantError(f"duplicate node id: {n.id!r}")
            _check_name(n.name)
            copied[n.id] = Node(
                id=n.id, name=n.name, parent_id=n.parent_id, children=list(n.children)
            )
        roots = [n.id for n in copied.values() if n.parent_id is None]
        if len(roots) != 1:
            raise TreeInvariantError(f"expected exactly one root, found {len(roots)}")
        model = cls.__new__(cls)
        model._nodes = copied
        model._root_id = roots[0]
        model.changed = Event()
        model.check_invariants()
        return model

    # ---------------------------------------------------------------- queries
    @property
    def root_id(self) -> str:
        return self._root_id

    @property
    def root(self) -> Node:
        return self._nodes[self._root_id]

    def node(self, node_id: str) -> Node:
        """Return the node (treat as read-only; mutate only via commands)."""
        try:
            return self._nodes[node_id]
        except KeyError:
            raise NodeNotFoundError(node_id) from None

    def get(self, node_id: str) -> Node | None:
        return self._nodes.get(node_id)

    def __contains__(self, node_id: object) -> bool:
        return node_id in self._nodes

    def __len__(self) -> int:
        return len(self._nodes)

    def __iter__(self) -> Iterator[str]:
        """Iterate node ids in pre-order (root first, children in order)."""
        return self.iter_preorder()

    def iter_preorder(self, start_id: str | None = None) -> Iterator[str]:
        start = self._root_id if start_id is None else self.node(start_id).id
        stack = [start]
        while stack:
            nid = stack.pop()
            yield nid
            stack.extend(reversed(self._nodes[nid].children))

    def nodes(self) -> Iterator[Node]:
        """Iterate nodes in pre-order."""
        for nid in self.iter_preorder():
            yield self._nodes[nid]

    def children_of(self, node_id: str) -> tuple[str, ...]:
        return tuple(self.node(node_id).children)

    def parent_of(self, node_id: str) -> str | None:
        return self.node(node_id).parent_id

    def index_in_parent(self, node_id: str) -> int | None:
        parent_id = self.node(node_id).parent_id
        if parent_id is None:
            return None
        return self._nodes[parent_id].children.index(node_id)

    def depth(self, node_id: str) -> int:
        d = 0
        cur = self.node(node_id).parent_id
        while cur is not None:
            d += 1
            cur = self._nodes[cur].parent_id
        return d

    # ------------------------------------------------------------- invariants
    def check_invariants(self) -> None:
        """Raise :class:`TreeInvariantError` unless the model is a valid rooted tree.

        Checks: exactly one root (== ``root_id``), map keys match node ids,
        every ``parent_id`` resolves, children lists and ``parent_id`` agree
        (each non-root node listed exactly once in its parent's children), and
        no cycles (every node reachable from the root).
        """
        nodes = self._nodes
        if self._root_id not in nodes:
            raise TreeInvariantError(f"root id {self._root_id!r} is not a node")
        roots = [nid for nid, n in nodes.items() if n.parent_id is None]
        if roots != [self._root_id]:
            raise TreeInvariantError(f"expected exactly one root, found {len(roots)}")
        for key, n in nodes.items():
            if key != n.id:
                raise TreeInvariantError(f"node stored under {key!r} has id {n.id!r}")
            if not isinstance(n.name, str):
                raise TreeInvariantError(f"node {n.id!r} has a non-string name")
            if n.parent_id is not None and n.parent_id not in nodes:
                raise TreeInvariantError(f"node {n.id!r} has unknown parent {n.parent_id!r}")
            if len(set(n.children)) != len(n.children):
                raise TreeInvariantError(f"node {n.id!r} lists a child more than once")
            for cid in n.children:
                child = nodes.get(cid)
                if child is None:
                    raise TreeInvariantError(f"node {n.id!r} lists unknown child {cid!r}")
                if child.parent_id != n.id:
                    raise TreeInvariantError(
                        f"node {cid!r} is listed under {n.id!r} but its parent is "
                        f"{child.parent_id!r}"
                    )
        listed: set[str] = set()
        for n in nodes.values():
            listed.update(n.children)
        for n in nodes.values():
            if n.parent_id is not None and n.id not in listed:
                raise TreeInvariantError(
                    f"node {n.id!r} is missing from its parent's children list"
                )
        # With consistent links, any node unreachable from the root lies on a cycle.
        seen: set[str] = set()
        stack = [self._root_id]
        while stack:
            nid = stack.pop()
            if nid in seen:
                raise TreeInvariantError(f"cycle detected at node {nid!r}")
            seen.add(nid)
            stack.extend(nodes[nid].children)
        if len(seen) != len(nodes):
            raise TreeInvariantError(
                f"cycle detected: {len(nodes) - len(seen)} node(s) unreachable from root"
            )

    # ------------------------------------------- mutation primitives (commands)
    def insert_node(
        self, parent_id: str, node_id: str, name: str = "", index: int | None = None
    ) -> int:
        """Create a leaf under ``parent_id`` at ``index`` (append if ``None``).

        For use by :class:`~gentree.core.commands.Command` implementations only.
        Returns the actual index. Validates fully before mutating.
        """
        parent = self.node(parent_id)
        _check_name(name)
        if not isinstance(node_id, str) or not node_id:
            raise TreeInvariantError(f"invalid node id: {node_id!r}")
        if node_id in self._nodes:
            raise TreeInvariantError(f"duplicate node id: {node_id!r}")
        count = len(parent.children)
        if index is None:
            index = count
        if not 0 <= index <= count:
            raise IndexError(f"child index {index} out of range 0..{count}")
        self._nodes[node_id] = Node(id=node_id, name=name, parent_id=parent_id)
        parent.children.insert(index, node_id)
        self.changed.emit(TreeChange(ChangeKind.ADDED, node_id, parent_id, index))
        return index

    def remove_leaf(self, node_id: str) -> tuple[str, int, str]:
        """Remove a non-root leaf. Returns ``(parent_id, index, name)``.

        For use by :class:`~gentree.core.commands.Command` implementations only.
        """
        n = self.node(node_id)
        if n.parent_id is None:
            raise TreeInvariantError("cannot remove the root node")
        if n.children:
            raise TreeInvariantError(f"cannot remove node {node_id!r}: it has children")
        parent = self._nodes[n.parent_id]
        index = parent.children.index(node_id)
        del parent.children[index]
        del self._nodes[node_id]
        self.changed.emit(TreeChange(ChangeKind.REMOVED, node_id, n.parent_id, index))
        return n.parent_id, index, n.name

    def set_name(self, node_id: str, name: str) -> str:
        """Set a node's name verbatim (no normalization). Returns the old name.

        For use by :class:`~gentree.core.commands.Command` implementations only.
        """
        n = self.node(node_id)
        _check_name(name)
        old = n.name
        n.name = name
        self.changed.emit(TreeChange(ChangeKind.RENAMED, node_id, n.parent_id))
        return old
