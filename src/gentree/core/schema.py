"""File schema: the on-disk document shape, validation and migrations.

The file is a single top-level document (encoded by a :mod:`~gentree.core.codec`)::

    {
      "format": "gentree", "version": 1, "app_version": "0.1.0",
      "title": "...", "created": "<ISO-8601>", "modified": "<ISO-8601>",
      "root_id": "<uuid4>",
      "nodes": [{"id": "<uuid4>", "name": "...", "parent_id": "<uuid4>|None", "order": 0}],
      "view": {"zoom": 1.0, "center_x": 0.0, "center_y": 0.0}
    }

Positions are never stored; they are always derived by the layout engine.

:func:`load_document` validates the whole raw document before building
anything and raises :class:`InvalidTreeFile` with a readable message on the
first problem, so a file is either loaded completely or not at all. A file
whose ``version`` is newer than :data:`CURRENT_VERSION` is loaded read-only
with a warning (as long as it still satisfies the current schema).
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, TypeGuard

from gentree import __version__
from gentree.core.model import Node, TreeInvariantError, TreeModel

__all__ = [
    "CURRENT_VERSION",
    "DEFAULT_TITLE",
    "FORMAT_NAME",
    "MIGRATIONS",
    "FileDict",
    "InvalidTreeFile",
    "TreeDocument",
    "TreeEncodeError",
    "ViewState",
    "check_encodable",
    "dump_document",
    "is_valid_node_id",
    "load_document",
    "migrate",
    "utc_now_iso",
]

FORMAT_NAME = "gentree"
CURRENT_VERSION = 1
DEFAULT_TITLE = "Untitled"

FileDict = dict[str, Any]
"""Plain, codec-independent representation of a file (a deep snapshot)."""


class InvalidTreeFile(Exception):  # noqa: N818 - name fixed by the spec
    """The file cannot be loaded. ``str(exc)`` is a readable, user-facing message."""


class TreeEncodeError(ValueError):
    """The in-memory document cannot be written (e.g. a name is not valid Unicode text)."""


def utc_now_iso() -> str:
    """Current UTC time as an ISO-8601 string with seconds precision."""
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def is_valid_node_id(value: object) -> TypeGuard[str]:
    """True if ``value`` is a uuid4 in canonical lowercase hyphenated form."""
    if not isinstance(value, str):
        return False
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return False
    return parsed.version == 4 and str(parsed) == value


@dataclass
class ViewState:
    """Saved viewport. Not part of the tree; restored by the UI on open."""

    zoom: float = 1.0
    center_x: float = 0.0
    center_y: float = 0.0


@dataclass
class TreeDocument:
    """A loaded or new document: the tree plus file metadata.

    ``read_only`` is set when the file was written by a newer format version;
    ``warnings`` holds readable messages for the user (not persisted).
    """

    model: TreeModel
    title: str = DEFAULT_TITLE
    created: str = field(default_factory=utc_now_iso)
    modified: str = ""
    app_version: str = __version__
    view: ViewState = field(default_factory=ViewState)
    read_only: bool = False
    warnings: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.modified:
            self.modified = self.created

    @classmethod
    def new(cls, title: str = DEFAULT_TITLE) -> TreeDocument:
        """A new document: one empty root node."""
        return cls(model=TreeModel(), title=title)


# --------------------------------------------------------------------- dump
def _check_text(value: str, what: str) -> None:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise TreeEncodeError(
            f"{what} contains characters that cannot be saved "
            f"(invalid Unicode at position {exc.start})"
        ) from None


def check_encodable(value: str, what: str = "The name") -> None:
    """Raise :class:`TreeEncodeError` if ``value`` could not be saved (e.g. lone surrogates)."""
    _check_text(value, what)


def dump_document(doc: TreeDocument) -> FileDict:
    """Return a deep, plain-data snapshot of ``doc`` in the current file format.

    The result shares no mutable state with the model, so it may be handed to
    another thread for encoding. Raises :class:`TreeEncodeError` if any text
    cannot be encoded as UTF-8 (e.g. lone surrogates). App version is always
    the running app's version.
    """
    model = doc.model
    nodes: list[dict[str, Any]] = []
    order_of: dict[str, int] = {model.root_id: 0}
    for node in model.nodes():  # pre-order: a parent is visited before its children
        _check_text(node.name, f"The name of node {node.id}")
        order = order_of.pop(node.id)
        order_of.update((cid, i) for i, cid in enumerate(node.children))
        nodes.append(
            {"id": node.id, "name": node.name, "parent_id": node.parent_id, "order": order}
        )
    _check_text(doc.title, "The title")
    return {
        "format": FORMAT_NAME,
        "version": CURRENT_VERSION,
        "app_version": __version__,
        "title": doc.title,
        "created": doc.created,
        "modified": doc.modified,
        "root_id": model.root_id,
        "nodes": nodes,
        "view": {
            "zoom": float(doc.view.zoom),
            "center_x": float(doc.view.center_x),
            "center_y": float(doc.view.center_y),
        },
    }


# --------------------------------------------------------------- migrations
Migration = Callable[[FileDict], FileDict]

MIGRATIONS: dict[int, Migration] = {}
"""``MIGRATIONS[n]`` upgrades a version-``n`` document to version ``n + 1``.

Empty while the format is at version 1. Each step must return a new dict and
set ``"version"`` to ``n + 1``.
"""


def migrate(raw: FileDict, migrations: Mapping[int, Migration] | None = None) -> FileDict:
    """Upgrade ``raw`` step by step to :data:`CURRENT_VERSION`.

    Documents already at (or beyond) the current version are returned as is.
    Raises :class:`InvalidTreeFile` if a needed migration step is missing.
    """
    steps = MIGRATIONS if migrations is None else migrations
    version = raw["version"]
    while version < CURRENT_VERSION:
        step = steps.get(version)
        if step is None:
            raise InvalidTreeFile(
                f"This file uses format version {version}, which can no longer be opened."
            )
        raw = step(raw)
        if raw.get("version") != version + 1:
            raise InvalidTreeFile(f"Internal error: migration from version {version} failed.")
        version += 1
    return raw


# --------------------------------------------------------------------- load
def _type_name(value: object) -> str:
    return "nothing" if value is None else type(value).__name__


def _is_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _opt_str(raw: Mapping[str, Any], key: str, default: str) -> str:
    if key not in raw:
        return default
    value = raw[key]
    if not isinstance(value, str):
        raise InvalidTreeFile(
            f"The file is damaged: '{key}' must be text, not {_type_name(value)}."
        )
    return value


def _opt_timestamp(raw: Mapping[str, Any], key: str, default: str) -> str:
    value = _opt_str(raw, key, default)
    try:
        datetime.fromisoformat(value)
    except ValueError:
        raise InvalidTreeFile(
            f"The file is damaged: '{key}' is not an ISO-8601 date and time ({value!r})."
        ) from None
    return value


def _load_view(raw: Mapping[str, Any]) -> ViewState:
    if "view" not in raw:
        return ViewState()
    view = raw["view"]
    if not isinstance(view, Mapping):
        raise InvalidTreeFile("The file is damaged: 'view' must be a document.")
    values: dict[str, float] = {}
    for key, default in (("zoom", 1.0), ("center_x", 0.0), ("center_y", 0.0)):
        value = view.get(key, default)
        if not _is_number(value):
            raise InvalidTreeFile(f"The file is damaged: 'view.{key}' must be a finite number.")
        values[key] = float(value)
    if values["zoom"] <= 0:
        raise InvalidTreeFile("The file is damaged: 'view.zoom' must be positive.")
    return ViewState(**values)


def _check_header(raw: object) -> tuple[Mapping[str, Any], int]:
    if not isinstance(raw, Mapping):
        raise InvalidTreeFile("This is not a Gentree file (no top-level document).")
    fmt = raw.get("format")
    if fmt != FORMAT_NAME:
        if fmt is None:
            raise InvalidTreeFile("This is not a Gentree file (the 'format' field is missing).")
        raise InvalidTreeFile(f"This is not a Gentree file (format is {fmt!r}).")
    version = raw.get("version")
    if not _is_int(version):
        raise InvalidTreeFile("The file is damaged: 'version' is missing or not a whole number.")
    if version < 1:
        raise InvalidTreeFile(f"The file is damaged: unsupported version {version}.")
    return raw, version


def _load_nodes(raw: Mapping[str, Any]) -> list[Node]:
    root_id = raw.get("root_id")
    if not isinstance(root_id, str):
        raise InvalidTreeFile("The file is damaged: 'root_id' is missing or not text.")
    entries = raw.get("nodes")
    if not isinstance(entries, list):
        raise InvalidTreeFile("The file is damaged: 'nodes' is missing or not a list.")
    if not entries:
        raise InvalidTreeFile("The file is damaged: it contains no people.")

    parsed: dict[str, tuple[str, str | None, int]] = {}
    for i, entry in enumerate(entries):
        where = f"person #{i + 1}"
        if not isinstance(entry, Mapping):
            raise InvalidTreeFile(f"The file is damaged: {where} is not a document.")
        nid = entry.get("id")
        if not is_valid_node_id(nid):
            raise InvalidTreeFile(f"The file is damaged: {where} has an invalid id {nid!r}.")
        if nid in parsed:
            raise InvalidTreeFile(f"The file is damaged: the id {nid} is used more than once.")
        name = entry.get("name")
        if not isinstance(name, str):
            raise InvalidTreeFile(
                f"The file is damaged: {where} has a name that is not text ({_type_name(name)})."
            )
        parent_id = entry.get("parent_id")
        if parent_id is not None and not isinstance(parent_id, str):
            raise InvalidTreeFile(f"The file is damaged: {where} has an invalid parent id.")
        order = entry.get("order")
        if not _is_int(order) or order < 0:
            raise InvalidTreeFile(f"The file is damaged: {where} has an invalid order {order!r}.")
        parsed[nid] = (name, parent_id, order)

    roots = [nid for nid, (_, pid, _) in parsed.items() if pid is None]
    if len(roots) != 1:
        raise InvalidTreeFile(
            f"The file is damaged: a tree needs exactly one root person, found {len(roots)}."
        )
    if roots[0] != root_id:
        raise InvalidTreeFile("The file is damaged: 'root_id' does not match the root person.")

    children: dict[str, list[tuple[int, str]]] = {nid: [] for nid in parsed}
    for nid, (_, pid, order) in parsed.items():
        if pid is None:
            continue
        if pid not in parsed:
            raise InvalidTreeFile(f"The file is damaged: the parent of {nid} ({pid}) is missing.")
        if pid == nid:
            raise InvalidTreeFile(f"The file is damaged: {nid} is its own parent.")
        children[pid].append((order, nid))
    for pid, kids in children.items():
        orders = [o for o, _ in kids]
        if len(set(orders)) != len(orders):
            raise InvalidTreeFile(
                f"The file is damaged: two children of {pid} have the same order."
            )
        kids.sort()

    # Every node must be reachable from the root; anything else lies on a cycle.
    seen: set[str] = set()
    stack = [root_id]
    while stack:
        cur = stack.pop()
        seen.add(cur)
        stack.extend(cid for _, cid in children[cur])
    if len(seen) != len(parsed):
        raise InvalidTreeFile(
            "The file is damaged: some people are not connected to the root "
            "(the parent links form a cycle)."
        )

    return [
        Node(id=nid, name=name, parent_id=pid, children=[cid for _, cid in children[nid]])
        for nid, (name, pid, _) in parsed.items()
    ]


def load_document(raw: object) -> TreeDocument:
    """Validate and build a :class:`TreeDocument` from a decoded file document.

    Raises :class:`InvalidTreeFile` (readable message) if anything is wrong;
    nothing is partially built. Unknown fields are ignored. Missing optional
    metadata (``app_version``, ``title``, ``created``, ``modified``, ``view``)
    falls back to defaults; present but mistyped metadata is an error.
    """
    mapping, version = _check_header(raw)
    warnings: list[str] = []
    read_only = False
    if version > CURRENT_VERSION:
        read_only = True
        warnings.append(
            f"This file was created by a newer version of Gentree (format version {version}). "
            "It is opened read-only to avoid losing data."
        )
        data: Mapping[str, Any] = mapping
    else:
        data = migrate(dict(mapping))

    nodes = _load_nodes(data)
    now = utc_now_iso()
    created = _opt_timestamp(data, "created", now)
    modified = _opt_timestamp(data, "modified", created)
    title = _opt_str(data, "title", DEFAULT_TITLE)
    app_version = _opt_str(data, "app_version", "")
    view = _load_view(data)
    try:
        model = TreeModel.from_nodes(nodes)
    except TreeInvariantError as exc:  # pragma: no cover - guarded by _load_nodes
        raise InvalidTreeFile(f"The file is damaged: {exc}.") from None
    return TreeDocument(
        model=model,
        title=title,
        created=created,
        modified=modified,
        app_version=app_version,
        view=view,
        read_only=read_only,
        warnings=warnings,
    )
