"""Tests for the core model, commands and undo stack (M1)."""

from __future__ import annotations

import ast
import uuid
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import gentree.core
from gentree.core.commands import (
    DEFAULT_UNDO_LIMIT,
    AddChildCommand,
    Command,
    RenameCommand,
    UndoStack,
)
from gentree.core.model import (
    ChangeKind,
    Event,
    Node,
    NodeNotFoundError,
    TreeChange,
    TreeInvariantError,
    TreeModel,
    new_node_id,
)

CORE_DIR = Path(gentree.core.__file__).parent

Snapshot = list[tuple[str, str, str | None, tuple[str, ...]]]


def snapshot(model: TreeModel) -> Snapshot:
    return [(n.id, n.name, n.parent_id, tuple(n.children)) for n in model.nodes()]


def is_uuid4(value: str) -> bool:
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return False
    return parsed.version == 4 and str(parsed) == value


def build(model: TreeModel, stack: UndoStack, parent: str, n: int) -> list[str]:
    ids = []
    for i in range(n):
        cmd = AddChildCommand(parent, f"child {i}")
        stack.push(cmd)
        ids.append(cmd.node_id)
    return ids


# --------------------------------------------------------------- architecture
def test_core_has_no_qt_imports() -> None:
    offenders: list[str] = []
    for path in CORE_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                root = name.split(".")[0]
                if root in {"PySide6", "PyQt5", "PyQt6", "PySide2", "shiboken6"}:
                    offenders.append(f"{path.name}: {name}")
    assert offenders == []


# ------------------------------------------------------------- new document
def test_new_document_has_single_empty_root() -> None:
    model = TreeModel()
    assert len(model) == 1
    root = model.root
    assert root.id == model.root_id
    assert root.name == ""
    assert root.parent_id is None
    assert root.is_root
    assert root.children == []
    assert is_uuid4(root.id)
    model.check_invariants()


def test_new_documents_get_distinct_root_ids() -> None:
    assert TreeModel().root_id != TreeModel().root_id


def test_new_node_id_is_uuid4() -> None:
    ids = {new_node_id() for _ in range(500)}
    assert len(ids) == 500
    assert all(is_uuid4(i) for i in ids)


def test_runtime_geometry_excluded_from_equality() -> None:
    a = Node(id="a", name="x")
    b = Node(id="a", name="x", x=10, y=20, w=140, h=56)
    assert a == b
    assert "x=10" not in repr(b)


# --------------------------------------------------------------- add child
def test_add_child_appends_and_links() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    a, b, c = build(model, stack, model.root_id, 3)
    assert model.children_of(model.root_id) == (a, b, c)
    for cid in (a, b, c):
        assert model.parent_of(cid) == model.root_id
        assert is_uuid4(cid)
        assert model.depth(cid) == 1
    assert model.index_in_parent(b) == 1
    assert model.index_in_parent(model.root_id) is None
    model.check_invariants()


def test_add_child_at_index() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    a, b = build(model, stack, model.root_id, 2)
    cmd = AddChildCommand(model.root_id, "mid", index=1)
    stack.push(cmd)
    assert model.children_of(model.root_id) == (a, cmd.node_id, b)
    stack.undo()
    assert model.children_of(model.root_id) == (a, b)
    stack.redo()
    assert model.children_of(model.root_id) == (a, cmd.node_id, b)


def test_add_child_default_name_is_empty() -> None:
    model = TreeModel()
    cmd = AddChildCommand(model.root_id)
    UndoStack(model).push(cmd)
    assert model.node(cmd.node_id).name == ""


def test_add_child_to_unknown_parent_fails_without_mutation() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    before = snapshot(model)
    with pytest.raises(NodeNotFoundError):
        stack.push(AddChildCommand("missing"))
    assert snapshot(model) == before
    assert not stack.can_undo()


def test_add_child_duplicate_id_rejected() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    with pytest.raises(TreeInvariantError):
        stack.push(AddChildCommand(model.root_id, node_id=model.root_id))
    cmd = AddChildCommand(model.root_id)
    stack.push(cmd)
    with pytest.raises(TreeInvariantError):
        stack.push(AddChildCommand(model.root_id, node_id=cmd.node_id))
    assert len(model) == 2
    model.check_invariants()


@pytest.mark.parametrize("index", [-1, 2, 99])
def test_add_child_bad_index_rejected(index: int) -> None:
    model = TreeModel()
    stack = UndoStack(model)
    build(model, stack, model.root_id, 1)
    before = snapshot(model)
    with pytest.raises(IndexError):
        stack.push(AddChildCommand(model.root_id, index=index))
    assert snapshot(model) == before


def test_wide_tree_100_children() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    ids = build(model, stack, model.root_id, 100)
    assert model.children_of(model.root_id) == tuple(ids)
    model.check_invariants()


def test_deep_tree_500_levels() -> None:
    model = TreeModel()
    stack = UndoStack(model, limit=1000)
    parent = model.root_id
    for _ in range(500):
        cmd = AddChildCommand(parent)
        stack.push(cmd)
        parent = cmd.node_id
    assert model.depth(parent) == 500
    assert len(list(model.iter_preorder())) == 501
    model.check_invariants()
    while stack.undo():
        pass
    assert len(model) == 1


def test_preorder_iteration_order() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    a, b = build(model, stack, model.root_id, 2)
    (a1, a2) = build(model, stack, a, 2)
    (b1,) = build(model, stack, b, 1)
    assert list(model) == [model.root_id, a, a1, a2, b, b1]
    assert list(model.iter_preorder(a)) == [a, a1, a2]
    assert [n.id for n in model.nodes()] == list(model)


# ------------------------------------------------------------------- rename
def test_rename_and_undo_redo() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    stack.push(RenameCommand(model.root_id, "Adam"))
    assert model.root.name == "Adam"
    stack.push(RenameCommand(model.root_id, "Eve"))
    assert stack.undo()
    assert model.root.name == "Adam"
    assert stack.undo()
    assert model.root.name == ""
    assert stack.redo()
    assert stack.redo()
    assert model.root.name == "Eve"


def test_rename_unknown_node_fails() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    with pytest.raises(NodeNotFoundError):
        stack.push(RenameCommand("nope", "x"))
    assert not stack.can_undo()


def test_rename_rejects_non_str() -> None:
    with pytest.raises(TypeError):
        RenameCommand("id", 42)  # type: ignore[arg-type]


def test_rename_same_name_is_noop() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    events: list[TreeChange] = []
    stack.push(RenameCommand(model.root_id, "Same"))
    model.changed.connect(events.append)
    assert stack.push(RenameCommand(model.root_id, "Same")) is False
    assert events == []
    assert stack.undo_count == 1


def test_names_stored_verbatim(unicode_names: dict[str, str]) -> None:
    model = TreeModel()
    stack = UndoStack(model)
    for key, name in unicode_names.items():
        cmd = AddChildCommand(model.root_id, name)
        stack.push(cmd)
        stored = model.node(cmd.node_id).name
        assert stored == name, key
        assert len(stored) == len(name), key
        # Rename path too
        stack.push(RenameCommand(cmd.node_id, "tmp"))
        stack.push(RenameCommand(cmd.node_id, name))
        assert model.node(cmd.node_id).name == name, key
    model.check_invariants()


def test_combining_marks_not_normalized(unicode_names: dict[str, str]) -> None:
    decomposed = unicode_names["combining_decomposed"]
    precomposed = unicode_names["combining_precomposed"]
    assert decomposed != precomposed
    model = TreeModel()
    stack = UndoStack(model)
    stack.push(RenameCommand(model.root_id, decomposed))
    assert model.root.name == decomposed
    assert "é" in model.root.name
    # Switching to the precomposed form is a real change, not a no-op.
    assert stack.push(RenameCommand(model.root_id, precomposed)) is True
    assert model.root.name == precomposed
    assert stack.undo()
    assert model.root.name == decomposed


def test_newlines_and_whitespace_preserved() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    name = "  first\nsecond\r\nthird\t "
    stack.push(RenameCommand(model.root_id, name))
    assert model.root.name == name


# ------------------------------------------------------------- observers
def test_changed_emits_one_event_per_command() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    events: list[TreeChange] = []
    model.changed.connect(events.append)
    add = AddChildCommand(model.root_id, "kid")
    stack.push(add)
    stack.push(RenameCommand(add.node_id, "Kid"))
    stack.undo()
    stack.undo()
    stack.redo()
    assert events == [
        TreeChange(ChangeKind.ADDED, add.node_id, model.root_id, 0),
        TreeChange(ChangeKind.RENAMED, add.node_id, model.root_id),
        TreeChange(ChangeKind.RENAMED, add.node_id, model.root_id),
        TreeChange(ChangeKind.REMOVED, add.node_id, model.root_id, 0),
        TreeChange(ChangeKind.ADDED, add.node_id, model.root_id, 0),
    ]


def test_observer_sees_post_mutation_state() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    seen: list[int] = []
    model.changed.connect(lambda _c: seen.append(len(model)))
    stack.push(AddChildCommand(model.root_id))
    assert seen == [2]


def test_failed_command_emits_nothing() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    events: list[TreeChange] = []
    model.changed.connect(events.append)
    with pytest.raises(IndexError):
        stack.push(AddChildCommand(model.root_id, index=5))
    with pytest.raises(NodeNotFoundError):
        stack.push(RenameCommand("missing", "x"))
    assert events == []


def test_event_connect_disconnect() -> None:
    event: Event[int] = Event()
    got: list[int] = []
    event.connect(got.append)
    event.connect(got.append)  # idempotent
    assert len(event) == 1
    event.emit(1)
    event.disconnect(got.append)
    event.emit(2)
    assert got == [1]
    with pytest.raises(ValueError):
        event.disconnect(got.append)


def test_event_observer_may_disconnect_during_emit() -> None:
    event: Event[int] = Event()
    got: list[str] = []

    def first(_v: int) -> None:
        got.append("first")
        event.disconnect(first)

    event.connect(first)
    event.connect(lambda _v: got.append("second"))
    event.emit(0)
    event.emit(0)
    assert got == ["first", "second", "second"]


def test_from_nodes_model_has_working_changed_event() -> None:
    model = TreeModel.from_nodes([Node(id="r")])
    events: list[TreeChange] = []
    model.changed.connect(events.append)
    UndoStack(model).push(AddChildCommand("r"))
    assert len(events) == 1


# ------------------------------------------------------------- invariants
def test_from_nodes_valid_tree_is_copied() -> None:
    src = [
        Node(id="r", name="Root", children=["a", "b"]),
        Node(id="a", name="A", parent_id="r"),
        Node(id="b", name="B", parent_id="r", children=["c"]),
        Node(id="c", name="C", parent_id="b"),
    ]
    model = TreeModel.from_nodes(src)
    assert model.root_id == "r"
    assert list(model) == ["r", "a", "b", "c"]
    src[0].children.append("zzz")
    assert model.children_of("r") == ("a", "b")


@pytest.mark.parametrize(
    ("nodes", "message"),
    [
        ([], "exactly one root"),
        ([Node(id="r"), Node(id="s")], "exactly one root"),
        ([Node(id="r", children=["r"]), Node(id="r")], "duplicate"),
        ([Node(id="r"), Node(id="a", parent_id="ghost")], "unknown parent"),
        ([Node(id="r", children=["ghost"])], "unknown child"),
        ([Node(id="r", children=["a", "a"]), Node(id="a", parent_id="r")], "more than once"),
        ([Node(id="r"), Node(id="a", parent_id="r")], "missing from its parent"),
        (
            [Node(id="r", children=["a"]), Node(id="a", parent_id="b"), Node(id="b")],
            "exactly one root",
        ),
        (
            [
                Node(id="r", children=["a"]),
                Node(id="a", parent_id="b"),
                Node(id="b", parent_id="r"),
            ],
            "listed under",
        ),
        (
            # Two-node cycle detached from the root, links otherwise consistent.
            [
                Node(id="r"),
                Node(id="a", parent_id="b", children=["b"]),
                Node(id="b", parent_id="a", children=["a"]),
            ],
            "cycle",
        ),
        ([Node(id="")], "invalid node id"),
    ],
)
def test_from_nodes_rejects_invalid(nodes: list[Node], message: str) -> None:
    with pytest.raises(TreeInvariantError, match=message):
        TreeModel.from_nodes(nodes)


def test_from_nodes_rejects_self_parent_cycle() -> None:
    with pytest.raises(TreeInvariantError, match="cycle"):
        TreeModel.from_nodes([Node(id="r"), Node(id="a", parent_id="a", children=["a"])])


def test_from_nodes_rejects_non_str_name() -> None:
    with pytest.raises(TypeError):
        TreeModel.from_nodes([Node(id="r", name=5)])  # type: ignore[arg-type]


def test_check_invariants_detects_corruption() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    (a,) = build(model, stack, model.root_id, 1)
    model.check_invariants()
    model.node(a).parent_id = "elsewhere"  # simulate corruption
    with pytest.raises(TreeInvariantError):
        model.check_invariants()


def test_root_cannot_be_removed() -> None:
    model = TreeModel()
    with pytest.raises(TreeInvariantError, match="root"):
        model.remove_leaf(model.root_id)


def test_non_leaf_cannot_be_removed() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    (a,) = build(model, stack, model.root_id, 1)
    build(model, stack, a, 1)
    with pytest.raises(TreeInvariantError, match="children"):
        model.remove_leaf(a)


def test_node_lookup() -> None:
    model = TreeModel()
    assert model.get("nope") is None
    assert "nope" not in model
    assert model.root_id in model
    with pytest.raises(NodeNotFoundError, match="nope"):
        model.node("nope")


# ------------------------------------------------------------- undo stack
def test_undo_redo_empty_stack() -> None:
    stack = UndoStack(TreeModel())
    assert not stack.can_undo() and not stack.can_redo()
    assert stack.undo() is False
    assert stack.redo() is False
    assert stack.undo_text == "" and stack.redo_text == ""


def test_undo_restores_exact_state_and_redo_reapplies() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    initial = snapshot(model)
    (a,) = build(model, stack, model.root_id, 1)
    build(model, stack, a, 2)
    stack.push(RenameCommand(a, "Renamed"))
    final = snapshot(model)
    while stack.undo():
        pass
    assert snapshot(model) == initial
    while stack.redo():
        pass
    assert snapshot(model) == final


def test_redo_keeps_same_node_ids() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    cmd = AddChildCommand(model.root_id, "x")
    stack.push(cmd)
    stack.undo()
    assert cmd.node_id not in model
    stack.redo()
    assert model.node(cmd.node_id).name == "x"


def test_push_clears_redo() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    stack.push(RenameCommand(model.root_id, "a"))
    stack.undo()
    assert stack.can_redo()
    stack.push(RenameCommand(model.root_id, "b"))
    assert not stack.can_redo()


def test_failed_push_keeps_redo_history() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    stack.push(RenameCommand(model.root_id, "a"))
    stack.undo()
    with pytest.raises(NodeNotFoundError):
        stack.push(RenameCommand("ghost", "b"))
    assert stack.can_redo()


def test_undo_text() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    stack.push(AddChildCommand(model.root_id))
    assert stack.undo_text == "Add Child"
    stack.push(RenameCommand(model.root_id, "x"))
    assert stack.undo_text == "Rename"
    stack.undo()
    assert stack.redo_text == "Rename"


def test_undo_limit_default_is_200() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    assert stack.limit == DEFAULT_UNDO_LIMIT == 200
    for i in range(250):
        stack.push(RenameCommand(model.root_id, f"name {i}"))
    assert stack.undo_count == 200
    undone = 0
    while stack.undo():
        undone += 1
    assert undone == 200
    # The 50 oldest entries were dropped, so state is after the 50th rename.
    assert model.root.name == "name 49"
    assert stack.redo_count == 200


def test_undo_limit_custom_and_validation() -> None:
    model = TreeModel()
    stack = UndoStack(model, limit=3)
    build(model, stack, model.root_id, 5)
    assert stack.undo_count == 3
    with pytest.raises(ValueError):
        UndoStack(model, limit=0)


def test_clear() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    stack.push(RenameCommand(model.root_id, "a"))
    stack.push(RenameCommand(model.root_id, "b"))
    stack.undo()
    stack.clear()
    assert not stack.can_undo() and not stack.can_redo()
    assert model.root.name == "a"


def test_command_undo_before_execute_errors() -> None:
    model = TreeModel()
    with pytest.raises(RuntimeError):
        AddChildCommand(model.root_id).undo(model)
    with pytest.raises(RuntimeError):
        RenameCommand(model.root_id, "x").undo(model)


def test_failing_undo_keeps_command_on_undo_stack() -> None:
    model = TreeModel()
    stack = UndoStack(model)

    class Broken(Command):
        def execute(self, model: TreeModel) -> None:
            pass

        def undo(self, model: TreeModel) -> None:
            raise RuntimeError("boom")

    stack.push(Broken())
    with pytest.raises(RuntimeError):
        stack.undo()
    assert stack.undo_count == 1
    assert stack.redo_count == 0


def test_stack_exposes_model() -> None:
    model = TreeModel()
    assert UndoStack(model).model is model


# ------------------------------------------------------------- property tests
_op = st.one_of(
    st.tuples(st.just("add"), st.integers(0, 10_000), st.text(max_size=8)),
    st.tuples(st.just("rename"), st.integers(0, 10_000), st.text(max_size=8)),
    st.tuples(st.just("undo"), st.just(0), st.just("")),
    st.tuples(st.just("redo"), st.just(0), st.just("")),
)


@settings(max_examples=150, deadline=None)
@given(st.lists(_op, max_size=60))
def test_random_operations_preserve_invariants(ops: list[tuple[str, int, str]]) -> None:
    model = TreeModel()
    stack = UndoStack(model, limit=1000)
    initial = snapshot(model)
    for kind, pick, text in ops:
        ids = list(model)
        target = ids[pick % len(ids)]
        if kind == "add":
            siblings = len(model.children_of(target))
            stack.push(AddChildCommand(target, text, index=pick % (siblings + 1)))
        elif kind == "rename":
            stack.push(RenameCommand(target, text))
        elif kind == "undo":
            stack.undo()
        else:
            stack.redo()
        model.check_invariants()
        assert len(set(model)) == len(model)
    # Undo everything returns to the original single empty root.
    final = snapshot(model)
    undone = 0
    while stack.undo():
        undone += 1
        model.check_invariants()
    assert snapshot(model) == initial
    for _ in range(undone):
        assert stack.redo()
    assert snapshot(model) == final


def test_from_nodes_wide_star_is_linear() -> None:
    """Regression: check_invariants used list membership per child (O(k^2) per parent)."""
    import time

    root = Node(id=new_node_id())
    kids = [Node(id=new_node_id(), parent_id=root.id) for _ in range(40_000)]
    root.children = [k.id for k in kids]
    start = time.perf_counter()
    model = TreeModel.from_nodes([root, *kids])
    elapsed = time.perf_counter() - start
    assert len(model) == 40_001
    assert elapsed < 2.0, f"from_nodes on a 40k-child star took {elapsed:.2f}s"


def test_check_invariants_detects_child_missing_from_parent_list() -> None:
    model = TreeModel()
    UndoStack(model).push(AddChildCommand(model.root_id, "a"))
    UndoStack(model).push(AddChildCommand(model.root_id, "b"))
    model.root.children.pop()  # corrupt on purpose
    with pytest.raises(TreeInvariantError, match="missing from its parent"):
        model.check_invariants()


# ------------------------------------------------------------- M9: history events
def test_undo_stack_changed_event() -> None:
    from gentree.core.commands import AddChildCommand, RenameCommand, UndoStack
    from gentree.core.model import TreeModel

    model = TreeModel()
    stack = UndoStack(model)
    seen: list[tuple[int, int]] = []
    stack.changed.connect(lambda s: seen.append((s.undo_count, s.redo_count)))
    cmd = AddChildCommand(model.root_id, "a")
    assert stack.push(cmd)
    assert not stack.push(RenameCommand(cmd.node_id, "a"))  # no-op: no event
    assert stack.undo()
    assert stack.redo()
    assert not stack.redo()  # nothing to redo: no event
    stack.clear()
    assert seen == [(1, 0), (0, 1), (1, 0), (0, 0)]


def test_undo_stack_changed_not_emitted_on_failure() -> None:
    import pytest as _pytest

    from gentree.core.commands import AddChildCommand, UndoStack
    from gentree.core.model import TreeModel

    model = TreeModel()
    stack = UndoStack(model)
    seen: list[object] = []
    stack.changed.connect(seen.append)
    with _pytest.raises(Exception):  # noqa: B017 - any failure from an invalid parent
        stack.push(AddChildCommand("missing-parent"))
    assert seen == []
