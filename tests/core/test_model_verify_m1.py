"""Independent tester verification for M1 (Core model)."""

from __future__ import annotations

import ast
import dataclasses
import random
import uuid
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import gentree
from gentree.core.commands import AddChildCommand, RenameCommand, UndoStack
from gentree.core.model import (
    ChangeKind,
    Node,
    NodeNotFoundError,
    TreeChange,
    TreeInvariantError,
    TreeModel,
)

SRC = Path(gentree.__file__).parent

Snap = list[tuple[str, str, str | None, tuple[str, ...]]]


def snap(model: TreeModel) -> Snap:
    return [(n.id, n.name, n.parent_id, tuple(n.children)) for n in model.nodes()]


def is_uuid4(value: str) -> bool:
    try:
        u = uuid.UUID(value)
    except ValueError:
        return False
    return u.version == 4 and str(u) == value


def add(stack: UndoStack, parent: str, name: str = "", index: int | None = None) -> str:
    cmd = AddChildCommand(parent, name, index=index)
    assert stack.push(cmd) is True
    return cmd.node_id


def assert_consistent(model: TreeModel) -> None:
    model.check_invariants()
    ids = list(model)
    assert len(ids) == len(set(ids)) == len(model)
    roots = [n for n in model.nodes() if n.parent_id is None]
    assert [r.id for r in roots] == [model.root_id]
    for n in model.nodes():
        for c in n.children:
            assert model.node(c).parent_id == n.id
        if n.parent_id is not None:
            assert model.node(n.parent_id).children.count(n.id) == 1


# ------------------------------------------------------------ architecture
def _calls_to(attr_names: set[str]) -> list[str]:
    hits: list[str] = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in attr_names
            ):
                hits.append(f"{path.relative_to(SRC)}")
    return hits


def test_mutation_primitives_called_only_from_commands_module() -> None:
    hits = _calls_to({"insert_node", "remove_leaf", "set_name"})
    assert set(hits) <= {"core/commands.py"}, hits


def test_no_direct_node_field_assignment_outside_model() -> None:
    offenders: list[str] = []
    for path in SRC.rglob("*.py"):
        rel = str(path.relative_to(SRC))
        if rel == "core/model.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            targets: list[ast.expr] = []
            if isinstance(node, ast.Assign):
                targets = list(node.targets)
            elif isinstance(node, ast.AugAssign | ast.AnnAssign):
                targets = [node.target]
            for t in targets:
                if isinstance(t, ast.Attribute) and t.attr in {"name", "parent_id", "children"}:
                    if isinstance(t.value, ast.Name) and t.value.id == "self":
                        continue  # command's own attributes
                    offenders.append(f"{rel}:{node.lineno}")
    assert offenders == []


def test_no_qt_anywhere_in_core_including_transitive_imports() -> None:
    import subprocess
    import sys

    code = (
        "import sys\n"
        "import gentree.core.model, gentree.core.commands, gentree.core.layout\n"
        "import gentree.core.schema, gentree.core.codec, gentree.core.persistence\n"
        "bad=[m for m in sys.modules if m.split('.')[0] in "
        "('PySide6','PyQt5','PyQt6','shiboken6')]\n"
        "print(bad); sys.exit(1 if bad else 0)\n"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


def test_node_has_no_out_of_scope_fields() -> None:
    names = {f.name for f in dataclasses.fields(Node)}
    assert names == {"id", "name", "parent_id", "children", "x", "y", "w", "h"}


def test_only_in_scope_commands_exist() -> None:
    import gentree.core.commands as cmds

    exported = set(cmds.__all__)
    assert not {n for n in exported if "Command" in n} - {
        "Command",
        "AddChildCommand",
        "RenameCommand",
    }
    lowered = " ".join(dir(TreeModel)).lower()
    for word in ("spouse", "gedcom", "photo", "birth", "death", "date"):
        assert word not in lowered


# ------------------------------------------------------------ ids / new doc
def test_new_document_single_empty_uuid4_root() -> None:
    m = TreeModel()
    assert len(m) == 1 and m.root.name == "" and m.root.children == []
    assert is_uuid4(m.root_id)


def test_generated_child_ids_are_unique_uuid4() -> None:
    m = TreeModel()
    s = UndoStack(m, limit=2000)
    ids = [add(s, m.root_id) for _ in range(1000)]
    assert len(set(ids)) == 1000
    assert all(is_uuid4(i) for i in ids)
    assert m.root_id not in ids


# ------------------------------------------------------------ verbatim names
ADVERSARIAL = [
    "",
    "é",
    "é",
    "محمد",  # Arabic
    "אברהם",  # Hebrew
    "张伟",  # CJK
    "अर्जुन",  # Devanagari
    "\U0001f468‍\U0001f469‍\U0001f467",  # ZWJ family
    "\U0001f3f3️‍\U0001f308",  # flag ZWJ with variation selector
    "a\nb\r\nc\rd",
    "\n",
    " \t ",
    "‏‮RTL override‬",
    "\x00nul",
    "x" * 100_000,
    "Ạ̊́",  # stacked combining marks
    "﻿BOM",
]


@pytest.mark.parametrize("name", ADVERSARIAL, ids=range(len(ADVERSARIAL)))
def test_name_stored_verbatim_via_add_and_rename(name: str) -> None:
    m = TreeModel()
    s = UndoStack(m)
    nid = add(s, m.root_id, name)
    assert m.node(nid).name == name
    assert [ord(c) for c in m.node(nid).name] == [ord(c) for c in name]
    s.push(RenameCommand(m.root_id, name))
    assert m.root.name == name
    s.push(RenameCommand(m.root_id, "other"))
    s.undo()
    assert m.root.name == name


def test_decomposed_and_precomposed_are_distinct_and_rename_is_real_change() -> None:
    m = TreeModel()
    s = UndoStack(m)
    events: list[TreeChange] = []
    m.changed.connect(events.append)
    assert s.push(RenameCommand(m.root_id, "é")) is True
    assert s.push(RenameCommand(m.root_id, "é")) is True
    assert m.root.name == "é"
    assert len(m.root.name) == 1
    s.undo()
    assert m.root.name == "é"
    assert len(m.root.name) == 2
    assert len(events) == 3


@settings(max_examples=200, deadline=None)
@given(st.text())
def test_any_text_roundtrips_exactly(name: str) -> None:
    m = TreeModel()
    s = UndoStack(m)
    s.push(RenameCommand(m.root_id, name))
    assert m.root.name == name


def test_non_str_name_in_add_child_fails_cleanly() -> None:
    m = TreeModel()
    s = UndoStack(m)
    events: list[TreeChange] = []
    m.changed.connect(events.append)
    before = snap(m)
    with pytest.raises(TypeError):
        s.push(AddChildCommand(m.root_id, b"bytes"))  # type: ignore[arg-type]
    assert snap(m) == before and events == [] and not s.can_undo()


# ------------------------------------------------------------ trees
def test_wide_100_children_order_and_undo() -> None:
    m = TreeModel()
    s = UndoStack(m)
    ids = [add(s, m.root_id, str(i)) for i in range(100)]
    assert m.children_of(m.root_id) == tuple(ids)
    assert_consistent(m)
    for _ in range(100):
        s.undo()
    assert len(m) == 1 and m.root.children == []


def test_deep_200_levels() -> None:
    m = TreeModel()
    s = UndoStack(m)
    p = m.root_id
    for _ in range(200):
        p = add(s, p)
    assert m.depth(p) == 200
    assert_consistent(m)


def test_insert_at_front_and_middle_keeps_order() -> None:
    m = TreeModel()
    s = UndoStack(m)
    a = add(s, m.root_id)
    b = add(s, m.root_id, index=0)
    c = add(s, m.root_id, index=1)
    assert m.children_of(m.root_id) == (b, c, a)
    s.undo()
    assert m.children_of(m.root_id) == (b, a)
    s.redo()
    assert m.children_of(m.root_id) == (b, c, a)


@settings(max_examples=100, deadline=None)
@given(st.lists(st.integers(min_value=0, max_value=10_000), max_size=80), st.randoms())
def test_random_trees_via_from_nodes(parents: list[int], rnd: random.Random) -> None:
    ids = [f"n{i}" for i in range(len(parents) + 1)]
    nodes = {ids[0]: Node(id=ids[0])}
    for i, pick in enumerate(parents, start=1):
        par = ids[pick % i]
        nodes[ids[i]] = Node(id=ids[i], name=ids[i], parent_id=par)
        nodes[par].children.append(ids[i])
    order = list(nodes.values())
    rnd.shuffle(order)
    m = TreeModel.from_nodes(order)
    assert m.root_id == "n0"
    assert_consistent(m)
    # Introduce a cycle: re-parent some non-root node under one of its descendants.
    if len(parents) >= 2:
        victim = ids[1 + rnd.randrange(len(parents))]
        desc = list(m.iter_preorder(victim))
        target = desc[-1]
        if target != victim:
            bad = {
                k: Node(id=v.id, name=v.name, parent_id=v.parent_id, children=list(v.children))
                for k, v in nodes.items()
            }
            old_par = bad[victim].parent_id
            assert old_par is not None
            bad[old_par].children.remove(victim)
            bad[victim].parent_id = target
            bad[target].children.append(victim)
            with pytest.raises(TreeInvariantError):
                TreeModel.from_nodes(bad.values())


def test_from_nodes_does_not_alias_input() -> None:
    src = [Node(id="r", children=["a"]), Node(id="a", parent_id="r")]
    m = TreeModel.from_nodes(src)
    src[1].name = "changed"
    src[0].children.clear()
    assert m.node("a").name == ""
    assert m.children_of("r") == ("a",)


def test_from_nodes_failure_is_all_or_nothing() -> None:
    with pytest.raises(TreeInvariantError):
        TreeModel.from_nodes(
            [Node(id="r", children=["a"]), Node(id="a", parent_id="r"), Node(id="a", parent_id="r")]
        )


# ------------------------------------------------------------ observers
def test_exactly_one_event_per_push_undo_redo_over_many_ops() -> None:
    m = TreeModel()
    s = UndoStack(m)
    events: list[TreeChange] = []
    m.changed.connect(events.append)
    count = 0
    a = add(s, m.root_id)
    count += 1
    add(s, a)
    count += 1
    s.push(RenameCommand(a, "x"))
    count += 1
    for _ in range(3):
        s.undo()
        count += 1
    for _ in range(3):
        s.redo()
        count += 1
    assert len(events) == count


def test_no_event_for_noop_or_failed_commands() -> None:
    m = TreeModel()
    s = UndoStack(m)
    events: list[TreeChange] = []
    m.changed.connect(events.append)
    assert s.push(RenameCommand(m.root_id, "")) is False  # same as current empty name
    for bad in (
        AddChildCommand("ghost"),
        AddChildCommand(m.root_id, index=1),
        AddChildCommand(m.root_id, index=-1),
        AddChildCommand(m.root_id, node_id=m.root_id),
        AddChildCommand(m.root_id, node_id=""),
        RenameCommand("ghost", "x"),
    ):
        with pytest.raises((TreeInvariantError, NodeNotFoundError, IndexError)):
            s.push(bad)
    assert events == []
    assert not s.can_undo() and not s.can_redo()
    assert len(m) == 1


def test_observer_receives_correct_payloads() -> None:
    m = TreeModel()
    s = UndoStack(m)
    a = add(s, m.root_id)
    events: list[TreeChange] = []
    m.changed.connect(events.append)
    b = add(s, m.root_id, index=0)
    s.undo()
    assert events == [
        TreeChange(ChangeKind.ADDED, b, m.root_id, 0),
        TreeChange(ChangeKind.REMOVED, b, m.root_id, 0),
    ]
    assert a in m


def test_multiple_observers_called_in_connect_order() -> None:
    m = TreeModel()
    s = UndoStack(m)
    order: list[str] = []
    m.changed.connect(lambda _c: order.append("layout"))
    m.changed.connect(lambda _c: order.append("scene"))
    m.changed.connect(lambda _c: order.append("save"))
    add(s, m.root_id)
    assert order == ["layout", "scene", "save"]


# ------------------------------------------------------------ undo stack
def test_undo_cap_200_with_add_child() -> None:
    m = TreeModel()
    s = UndoStack(m)
    ids = [add(s, m.root_id) for _ in range(201)]
    assert s.undo_count == 200
    n = 0
    while s.undo():
        n += 1
    assert n == 200
    assert m.children_of(m.root_id) == (ids[0],)
    assert_consistent(m)
    while s.redo():
        pass
    assert m.children_of(m.root_id) == tuple(ids)
    assert_consistent(m)


def test_repeated_undo_redo_cycles_are_stable() -> None:
    m = TreeModel()
    s = UndoStack(m)
    a = add(s, m.root_id, "A")
    add(s, a, "B")
    s.push(RenameCommand(a, "é"))
    final = snap(m)
    for _ in range(50):
        while s.undo():
            pass
        assert len(m) == 1 and m.root.name == ""
        while s.redo():
            pass
        assert snap(m) == final


def test_undo_after_partial_redo_then_new_push_discards_redo_branch() -> None:
    m = TreeModel()
    s = UndoStack(m)
    a = add(s, m.root_id)
    b = add(s, m.root_id)
    s.undo()
    s.undo()
    s.redo()  # a back
    c = add(s, m.root_id)
    assert not s.can_redo()
    assert m.children_of(m.root_id) == (a, c)
    assert b not in m
    assert_consistent(m)
