"""Tests for the file schema, validation, migrations and the BSON codec (M2)."""

from __future__ import annotations

import contextlib
import copy
import random
import uuid
from typing import Any

import bson
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from gentree import __version__
from gentree.core import schema
from gentree.core.codec import (
    FILE_EXTENSION,
    BsonCodec,
    Codec,
    decode_document,
    encode_document,
)
from gentree.core.commands import AddChildCommand, RenameCommand, UndoStack
from gentree.core.model import TreeModel, new_node_id
from gentree.core.schema import (
    CURRENT_VERSION,
    DEFAULT_TITLE,
    FORMAT_NAME,
    InvalidTreeFile,
    TreeDocument,
    TreeEncodeError,
    ViewState,
    dump_document,
    is_valid_node_id,
    load_document,
    migrate,
)

# ----------------------------------------------------------------- helpers
Shape = list[tuple[str, str, str | None, tuple[str, ...]]]


def shape(model: TreeModel) -> Shape:
    return [(n.id, n.name, n.parent_id, tuple(n.children)) for n in model.nodes()]


def roundtrip(doc: TreeDocument) -> TreeDocument:
    return decode_document(encode_document(doc))


def sample_doc(names: list[str] | None = None) -> TreeDocument:
    """Root with children (one per name) and one grandchild under the first child."""
    doc = TreeDocument.new(title="Family")
    stack = UndoStack(doc.model)
    root = doc.model.root_id
    stack.push(RenameCommand(root, "Root"))
    ids: list[str] = []
    for name in names or ["A", "B", "C"]:
        cmd = AddChildCommand(root, name)
        stack.push(cmd)
        ids.append(cmd.node_id)
    stack.push(AddChildCommand(ids[0], "grandchild"))
    doc.view = ViewState(zoom=1.5, center_x=-12.25, center_y=300.0)
    return doc


def valid_raw() -> dict[str, Any]:
    """A small valid raw file document (root -> a, b; a -> c)."""
    return copy.deepcopy(dump_document(sample_doc()))


def expect_invalid(raw: object, match: str | None = None) -> InvalidTreeFile:
    with pytest.raises(InvalidTreeFile, match=match) as info:
        load_document(raw)
    message = str(info.value)
    assert message and "Traceback" not in message
    return info.value


def expect_invalid_bytes(data: bytes) -> None:
    with pytest.raises(InvalidTreeFile) as info:
        decode_document(data)
    assert str(info.value)


# -------------------------------------------------------- file document shape
def test_dump_has_exact_top_level_fields() -> None:
    raw = dump_document(sample_doc())
    assert set(raw) == {
        "format",
        "version",
        "app_version",
        "title",
        "created",
        "modified",
        "root_id",
        "nodes",
        "view",
    }
    assert raw["format"] == "gentree" == FORMAT_NAME
    assert raw["version"] == 1 == CURRENT_VERSION
    assert raw["app_version"] == __version__
    assert raw["title"] == "Family"
    assert set(raw["view"]) == {"zoom", "center_x", "center_y"}
    assert raw["view"] == {"zoom": 1.5, "center_x": -12.25, "center_y": 300.0}


def test_nodes_have_exact_fields_and_no_positions() -> None:
    doc = sample_doc()
    for node in doc.model.nodes():  # runtime geometry must never be persisted
        node.x, node.y, node.w, node.h = 10.0, 20.0, 140.0, 56.0
    raw = dump_document(doc)
    assert len(raw["nodes"]) == len(doc.model)
    for entry in raw["nodes"]:
        assert set(entry) == {"id", "name", "parent_id", "order"}
    decoded = bson.decode(encode_document(doc))
    for entry in decoded["nodes"]:
        assert set(entry) == {"id", "name", "parent_id", "order"}


def test_dump_orders_and_parents() -> None:
    doc = sample_doc()
    raw = dump_document(doc)
    by_id = {e["id"]: e for e in raw["nodes"]}
    root = doc.model.root
    assert raw["root_id"] == root.id
    assert by_id[root.id]["parent_id"] is None and by_id[root.id]["order"] == 0
    for i, cid in enumerate(root.children):
        assert by_id[cid]["parent_id"] == root.id
        assert by_id[cid]["order"] == i


def test_timestamps_are_iso8601() -> None:
    from datetime import datetime

    raw = dump_document(TreeDocument.new())
    for key in ("created", "modified"):
        assert isinstance(raw[key], str)
        assert datetime.fromisoformat(raw[key]).tzinfo is not None


def test_snapshot_is_independent_of_model() -> None:
    doc = sample_doc()
    raw = dump_document(doc)
    before = copy.deepcopy(raw)
    stack = UndoStack(doc.model)
    stack.push(AddChildCommand(doc.model.root_id, "later"))
    stack.push(RenameCommand(doc.model.root_id, "changed"))
    doc.view.zoom = 2.0
    assert raw == before


def test_encoded_bytes_are_plain_bson() -> None:
    data = encode_document(sample_doc())
    assert isinstance(data, bytes)
    decoded = bson.decode(data)
    assert decoded["format"] == "gentree"
    assert FILE_EXTENSION == ".gtree"


def test_bson_codec_satisfies_protocol() -> None:
    codec: Codec = BsonCodec()
    raw = dump_document(sample_doc())
    assert codec.decode(codec.encode(raw)) == raw


# -------------------------------------------------------------- round trips
def test_new_document_roundtrip() -> None:
    doc = TreeDocument.new()
    assert len(doc.model) == 1 and doc.model.root.name == ""
    assert doc.title == DEFAULT_TITLE
    back = roundtrip(doc)
    assert shape(back.model) == shape(doc.model)
    assert back.model.root.name == ""
    assert not back.read_only and back.warnings == []


def test_full_roundtrip_preserves_everything() -> None:
    doc = sample_doc()
    back = roundtrip(doc)
    assert shape(back.model) == shape(doc.model)
    assert back.model.root_id == doc.model.root_id
    assert back.title == doc.title
    assert back.created == doc.created
    assert back.modified == doc.modified
    assert back.app_version == __version__
    assert back.view == doc.view
    back.model.check_invariants()


def test_roundtrip_result_is_editable() -> None:
    back = roundtrip(sample_doc())
    stack = UndoStack(back.model)
    stack.push(AddChildCommand(back.model.root_id, "new"))
    back.model.check_invariants()
    assert roundtrip(back).model.root.children[-1] == back.model.root.children[-1]


@pytest.mark.parametrize(
    "key",
    [
        "arabic",
        "hebrew",
        "cjk",
        "cyrillic",
        "devanagari",
        "combining_decomposed",
        "combining_precomposed",
        "zwj_emoji",
        "newlines",
        "empty",
        "whitespace",
        "mixed_bidi",
        "astral",
        "long",
    ],
)
def test_unicode_name_roundtrip(unicode_names: dict[str, str], key: str) -> None:
    name = unicode_names[key]
    doc = TreeDocument.new(title=name)
    UndoStack(doc.model).push(RenameCommand(doc.model.root_id, name))
    UndoStack(doc.model).push(AddChildCommand(doc.model.root_id, name))
    back = roundtrip(doc)
    assert back.model.root.name == name
    assert back.model.node(back.model.root.children[0]).name == name
    assert back.title == name
    assert len(back.model.root.name) == len(name)  # same code points, no normalization


def test_all_fixture_names_in_one_file(unicode_names: dict[str, str]) -> None:
    names = list(unicode_names.values())
    doc = sample_doc(names)
    back = roundtrip(doc)
    assert [back.model.node(c).name for c in back.model.root.children] == names


def test_combining_marks_stay_distinct_from_precomposed(unicode_names: dict[str, str]) -> None:
    decomposed = unicode_names["combining_decomposed"]
    precomposed = unicode_names["combining_precomposed"]
    assert decomposed != precomposed
    assert "́" in decomposed and "é" in precomposed
    back = roundtrip(sample_doc([decomposed, precomposed]))
    a, b = (back.model.node(c).name for c in back.model.root.children)
    assert a == decomposed and b == precomposed
    assert a != b
    assert "́" in a and "é" not in a
    assert "é" in b and "́" not in b


def test_newlines_preserved_exactly() -> None:
    name = "a\nb\r\nc\rd\n\n"
    back = roundtrip(sample_doc([name]))
    assert back.model.node(back.model.root.children[0]).name == name


def test_zwj_emoji_sequence_preserved() -> None:
    family = "\U0001f468‍\U0001f469‍\U0001f467‍\U0001f466"
    back = roundtrip(sample_doc([family]))
    assert back.model.node(back.model.root.children[0]).name == family


def test_nul_character_in_name_roundtrips() -> None:
    name = "a\x00b"
    back = roundtrip(sample_doc([name]))
    assert back.model.node(back.model.root.children[0]).name == name


def test_lone_surrogate_name_cannot_be_encoded() -> None:
    doc = sample_doc(["bad \ud800 name"])
    with pytest.raises(TreeEncodeError, match="cannot be saved"):
        dump_document(doc)
    with pytest.raises(TreeEncodeError):
        encode_document(doc)


def test_codec_encode_rejects_lone_surrogate_directly() -> None:
    raw = valid_raw()
    raw["nodes"][0]["name"] = "\udfff"
    with pytest.raises(TreeEncodeError):
        BsonCodec().encode(raw)


valid_text = st.text(st.characters(blacklist_categories=("Cs",)), max_size=40)


@settings(max_examples=150, deadline=None)
@given(names=st.lists(valid_text, min_size=0, max_size=8), title=valid_text)
def test_arbitrary_unicode_roundtrip(names: list[str], title: str) -> None:
    doc = TreeDocument.new(title=title)
    stack = UndoStack(doc.model)
    for name in names:
        stack.push(AddChildCommand(doc.model.root_id, name))
    back = roundtrip(doc)
    assert shape(back.model) == shape(doc.model)
    assert back.title == title


@settings(max_examples=60, deadline=None)
@given(parents=st.lists(st.integers(min_value=0, max_value=10_000), max_size=60))
def test_random_tree_roundtrip(parents: list[int]) -> None:
    model = TreeModel()
    stack = UndoStack(model)
    ids = [model.root_id]
    for i, p in enumerate(parents):
        cmd = AddChildCommand(ids[p % len(ids)], f"n{i}", index=0 if i % 3 == 0 else None)
        stack.push(cmd)
        ids.append(cmd.node_id)
    doc = TreeDocument(model=model)
    back = roundtrip(doc)
    assert shape(back.model) == shape(model)


def test_children_order_from_order_field_not_list_position() -> None:
    raw = valid_raw()
    expected = shape(load_document(copy.deepcopy(raw)).model)
    random.Random(1).shuffle(raw["nodes"])
    raw["nodes"].reverse()
    assert shape(load_document(raw).model) == expected


def test_order_gaps_are_tolerated() -> None:
    raw = valid_raw()
    root_id = raw["root_id"]
    kids = [e for e in raw["nodes"] if e["parent_id"] == root_id]
    for e, order in zip(kids, (5, 17, 400), strict=True):
        e["order"] = order
    doc = load_document(raw)
    assert list(doc.model.root.children) == [e["id"] for e in kids]


def test_deep_tree_roundtrip() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    parent = model.root_id
    for i in range(500):
        cmd = AddChildCommand(parent, str(i))
        stack.push(cmd)
        parent = cmd.node_id
    back = roundtrip(TreeDocument(model=model))
    assert shape(back.model) == shape(model)
    assert back.model.depth(parent) == 500


# ------------------------------------------------------------- byte corruption
def test_empty_bytes_rejected() -> None:
    expect_invalid_bytes(b"")


@pytest.mark.parametrize(
    "data",
    [
        b"garbage!",
        b"\x00\x00\x00\x00",
        b"\xff" * 64,
        b'{"format": "gentree", "version": 1}',
        b"PK\x03\x04 not a zip either",
        "plain text name محمد".encode(),
    ],
)
def test_garbage_bytes_rejected(data: bytes) -> None:
    expect_invalid_bytes(data)


def test_every_truncation_rejected() -> None:
    data = encode_document(sample_doc())
    for cut in range(len(data)):
        expect_invalid_bytes(data[:cut])


def test_trailing_garbage_rejected() -> None:
    data = encode_document(sample_doc())
    expect_invalid_bytes(data + b"\x00")
    expect_invalid_bytes(data + data)


def test_invalid_utf8_in_name_rejected() -> None:
    doc = sample_doc(["XYZW"])
    data = encode_document(doc)
    assert data.count(b"XYZW") == 1
    expect_invalid_bytes(data.replace(b"XYZW", b"\xff\xfe\xc0\x80"))


def test_empty_bson_document_rejected() -> None:
    expect_invalid_bytes(bson.encode({}))


def test_bson_non_gentree_document_rejected() -> None:
    expect_invalid_bytes(bson.encode({"hello": "world", "nodes": []}))


@settings(
    max_examples=300,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(data=st.data())
def test_random_byte_corruption_never_partially_loads(data: st.DataObject) -> None:
    original = encode_document(sample_doc())
    buf = bytearray(original)
    flips = data.draw(st.integers(min_value=1, max_value=4))
    for _ in range(flips):
        pos = data.draw(st.integers(min_value=0, max_value=len(buf) - 1))
        buf[pos] = data.draw(st.integers(min_value=0, max_value=255))
    try:
        doc = decode_document(bytes(buf))
    except InvalidTreeFile as exc:
        assert str(exc)
    else:  # corruption may land in a name: then the result must still be a valid tree
        doc.model.check_invariants()


@settings(max_examples=200, deadline=None)
@given(blob=st.binary(max_size=200))
def test_random_bytes_only_raise_invalid_tree_file(blob: bytes) -> None:
    with contextlib.suppress(InvalidTreeFile):
        decode_document(blob)


# ------------------------------------------------------- structural validation
@pytest.mark.parametrize("raw", [None, [], "gentree", 42, b"bytes"])
def test_non_mapping_rejected(raw: object) -> None:
    expect_invalid(raw, "not a Gentree file")


def test_missing_format_rejected() -> None:
    raw = valid_raw()
    del raw["format"]
    expect_invalid(raw, "not a Gentree file")


@pytest.mark.parametrize("fmt", ["Gentree", "gentree2", "", 1, None])
def test_wrong_format_rejected(fmt: object) -> None:
    raw = valid_raw()
    raw["format"] = fmt
    expect_invalid(raw, "not a Gentree file")


@pytest.mark.parametrize("version", ["1", 1.0, True, None, 0, -1, [1]])
def test_bad_version_rejected(version: object) -> None:
    raw = valid_raw()
    raw["version"] = version
    expect_invalid(raw, "version")


def test_missing_version_rejected() -> None:
    raw = valid_raw()
    del raw["version"]
    expect_invalid(raw, "version")


def test_newer_version_opens_read_only_with_warning() -> None:
    raw = valid_raw()
    expected = shape(load_document(copy.deepcopy(raw)).model)
    raw["version"] = CURRENT_VERSION + 1
    raw["future_field"] = {"anything": [1, 2, 3]}
    doc = load_document(raw)
    assert doc.read_only
    assert len(doc.warnings) == 1
    assert "newer version" in doc.warnings[0] and "read-only" in doc.warnings[0]
    assert shape(doc.model) == expected


def test_newer_version_through_bytes() -> None:
    raw = valid_raw()
    raw["version"] = 7
    doc = decode_document(bson.encode(raw))
    assert doc.read_only and doc.warnings


def test_newer_version_still_validated() -> None:
    raw = valid_raw()
    raw["version"] = CURRENT_VERSION + 1
    raw["nodes"] = []
    expect_invalid(raw)


def test_current_version_is_not_read_only() -> None:
    doc = load_document(valid_raw())
    assert not doc.read_only and doc.warnings == []


@pytest.mark.parametrize("value", [None, 5, ["x"]])
def test_bad_root_id_rejected(value: object) -> None:
    raw = valid_raw()
    raw["root_id"] = value
    expect_invalid(raw, "root_id")


def test_root_id_mismatch_rejected() -> None:
    raw = valid_raw()
    raw["root_id"] = raw["nodes"][1]["id"]
    expect_invalid(raw, "root_id")


def test_unknown_root_id_rejected() -> None:
    raw = valid_raw()
    raw["root_id"] = new_node_id()
    expect_invalid(raw, "root_id")


@pytest.mark.parametrize("nodes", [None, {}, "nodes", 3])
def test_nodes_not_a_list_rejected(nodes: object) -> None:
    raw = valid_raw()
    raw["nodes"] = nodes
    expect_invalid(raw, "nodes")


def test_empty_nodes_rejected() -> None:
    raw = valid_raw()
    raw["nodes"] = []
    expect_invalid(raw, "no people")


@pytest.mark.parametrize("entry", [None, "x", 1, ["id"]])
def test_node_entry_not_a_document_rejected(entry: object) -> None:
    raw = valid_raw()
    raw["nodes"].append(entry)
    expect_invalid(raw, "not a document")


def test_two_roots_rejected() -> None:
    raw = valid_raw()
    raw["nodes"][1]["parent_id"] = None
    expect_invalid(raw, "exactly one root")


def test_no_root_rejected() -> None:
    raw = valid_raw()
    raw["nodes"][0]["parent_id"] = raw["nodes"][1]["id"]
    expect_invalid(raw, "exactly one root")


def test_unresolvable_parent_rejected() -> None:
    raw = valid_raw()
    raw["nodes"][2]["parent_id"] = new_node_id()
    expect_invalid(raw, "parent .* is missing")


def test_self_parent_rejected() -> None:
    raw = valid_raw()
    entry = raw["nodes"][2]
    entry["parent_id"] = entry["id"]
    expect_invalid(raw, "own parent")


def test_cycle_rejected() -> None:
    raw = valid_raw()
    a, b = new_node_id(), new_node_id()
    raw["nodes"].append({"id": a, "name": "a", "parent_id": b, "order": 0})
    raw["nodes"].append({"id": b, "name": "b", "parent_id": a, "order": 0})
    expect_invalid(raw, "cycle")


def test_long_cycle_rejected() -> None:
    raw = valid_raw()
    ids = [new_node_id() for _ in range(50)]
    for i, nid in enumerate(ids):
        raw["nodes"].append({"id": nid, "name": "", "parent_id": ids[i - 1], "order": 0})
    expect_invalid(raw, "cycle")


def test_duplicate_ids_rejected() -> None:
    raw = valid_raw()
    dup = dict(raw["nodes"][1])
    dup["order"] = 99
    raw["nodes"].append(dup)
    expect_invalid(raw, "more than once")


@pytest.mark.parametrize(
    "bad_id",
    [
        None,
        "",
        7,
        "not-a-uuid",
        str(uuid.uuid1()),
        str(uuid.uuid4()).upper(),
        uuid.uuid4().hex,
        "{" + str(uuid.uuid4()) + "}",
    ],
)
def test_invalid_node_id_rejected(bad_id: object) -> None:
    raw = valid_raw()
    leaf = next(e for e in raw["nodes"] if e["name"] == "grandchild")
    leaf["id"] = bad_id
    expect_invalid(raw, "invalid id")


def test_is_valid_node_id() -> None:
    assert is_valid_node_id(new_node_id())
    assert not is_valid_node_id(str(uuid.uuid1()))
    assert not is_valid_node_id(None)


@pytest.mark.parametrize("name", [None, 5, b"bytes", ["a"], {"a": 1}])
def test_non_text_name_rejected(name: object) -> None:
    raw = valid_raw()
    raw["nodes"][1]["name"] = name
    expect_invalid(raw, "name")


def test_missing_name_rejected() -> None:
    raw = valid_raw()
    del raw["nodes"][1]["name"]
    expect_invalid(raw, "name")


@pytest.mark.parametrize("parent", [5, ["x"], b"x"])
def test_non_text_parent_rejected(parent: object) -> None:
    raw = valid_raw()
    raw["nodes"][1]["parent_id"] = parent
    expect_invalid(raw, "parent")


@pytest.mark.parametrize("order", [None, -1, 1.5, "0", True])
def test_bad_order_rejected(order: object) -> None:
    raw = valid_raw()
    raw["nodes"][1]["order"] = order
    expect_invalid(raw, "order")


def test_duplicate_sibling_order_rejected() -> None:
    raw = valid_raw()
    root_id = raw["root_id"]
    kids = [e for e in raw["nodes"] if e["parent_id"] == root_id]
    kids[1]["order"] = kids[0]["order"]
    expect_invalid(raw, "same order")


# ----------------------------------------------------------------- metadata
def test_missing_optional_metadata_uses_defaults() -> None:
    raw = valid_raw()
    for key in ("app_version", "title", "created", "modified", "view"):
        del raw[key]
    doc = load_document(raw)
    assert doc.title == DEFAULT_TITLE
    assert doc.view == ViewState()
    assert doc.created and doc.modified == doc.created
    assert doc.app_version == ""


def test_unknown_fields_ignored() -> None:
    raw = valid_raw()
    raw["extra"] = 1
    raw["nodes"][0]["x"] = 123.0
    raw["nodes"][0]["y"] = 456.0
    doc = load_document(raw)
    assert not doc.read_only
    assert "extra" not in dump_document(doc)


@pytest.mark.parametrize("key", ["title", "app_version", "created", "modified"])
def test_non_text_metadata_rejected(key: str) -> None:
    raw = valid_raw()
    raw[key] = 12
    expect_invalid(raw, key)


@pytest.mark.parametrize("key", ["created", "modified"])
def test_non_iso_timestamp_rejected(key: str) -> None:
    raw = valid_raw()
    raw[key] = "yesterday"
    expect_invalid(raw, "ISO-8601")


def test_old_app_version_preserved_on_load_and_replaced_on_save() -> None:
    raw = valid_raw()
    raw["app_version"] = "0.0.1"
    doc = load_document(raw)
    assert doc.app_version == "0.0.1"
    assert dump_document(doc)["app_version"] == __version__


@pytest.mark.parametrize(
    "view",
    [
        "x",
        {"zoom": "1"},
        {"zoom": 0},
        {"zoom": -1.0},
        {"zoom": float("nan")},
        {"center_x": float("inf")},
        {"center_y": True},
    ],
)
def test_bad_view_rejected(view: object) -> None:
    raw = valid_raw()
    raw["view"] = view
    expect_invalid(raw, "view")


def test_partial_view_uses_defaults() -> None:
    raw = valid_raw()
    raw["view"] = {"zoom": 2}
    doc = load_document(raw)
    assert doc.view == ViewState(zoom=2.0, center_x=0.0, center_y=0.0)


# ------------------------------------------------------------ no partial load
def test_failed_load_leaves_no_trace() -> None:
    """A bad entry late in the list must fail the whole load (nothing returned)."""
    raw = valid_raw()
    raw["nodes"].append({"id": "bad", "name": "x", "parent_id": raw["root_id"], "order": 9})
    result: list[TreeDocument] = []
    with pytest.raises(InvalidTreeFile):
        result.append(load_document(raw))
    assert result == []


def test_load_does_not_mutate_input() -> None:
    raw = valid_raw()
    before = copy.deepcopy(raw)
    load_document(raw)
    assert raw == before


# --------------------------------------------------------------- migrations
def test_migrations_registry_empty_at_v1() -> None:
    assert CURRENT_VERSION == 1
    assert schema.MIGRATIONS == {}


def test_migrate_noop_for_current_version() -> None:
    raw = valid_raw()
    assert migrate(raw) is raw


def test_migrate_applies_steps_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(schema, "CURRENT_VERSION", 3)
    calls: list[int] = []

    def step(n: int) -> schema.Migration:
        def run(raw: dict[str, Any]) -> dict[str, Any]:
            calls.append(n)
            return {**raw, "version": n + 1, f"m{n}": True}

        return run

    out = migrate({"version": 1}, {1: step(1), 2: step(2)})
    assert calls == [1, 2]
    assert out == {"version": 3, "m1": True, "m2": True}


def test_migrate_missing_step_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(schema, "CURRENT_VERSION", 2)
    with pytest.raises(InvalidTreeFile, match="version 1"):
        migrate({"version": 1}, {})


def test_migrate_bad_step_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(schema, "CURRENT_VERSION", 2)
    with pytest.raises(InvalidTreeFile):
        migrate({"version": 1}, {1: lambda raw: dict(raw)})


def test_load_runs_migrations(monkeypatch: pytest.MonkeyPatch) -> None:
    """An older file is upgraded before validation (simulated v0 -> v1 rename of a field)."""
    raw = valid_raw()
    raw["people"] = raw.pop("nodes")

    def v1_to_v2(old: dict[str, Any]) -> dict[str, Any]:
        new = {k: v for k, v in old.items() if k != "people"}
        new["nodes"] = old["people"]
        new["version"] = 2
        return new

    monkeypatch.setattr(schema, "CURRENT_VERSION", 2)
    monkeypatch.setattr(schema, "MIGRATIONS", {1: v1_to_v2})
    doc = load_document(raw)
    assert not doc.read_only
    assert len(doc.model) == 5


def test_dump_and_load_wide_star_are_linear() -> None:
    """Regression: dump_document used list.index per node (O(k^2) for a wide parent)."""
    import time

    model = TreeModel()
    root = model.root_id
    stack = UndoStack(model)
    for i in range(40_000):
        stack.push(AddChildCommand(root, str(i)))
    doc = TreeDocument(model=model)
    start = time.perf_counter()
    raw = dump_document(doc)
    dumped = time.perf_counter() - start
    assert [e["order"] for e in raw["nodes"][1:]] == list(range(40_000))
    start = time.perf_counter()
    back = load_document(raw)
    loaded = time.perf_counter() - start
    assert back.model.root.children == model.root.children
    assert dumped < 2.0, f"dump of a 40k-child star took {dumped:.2f}s"
    assert loaded < 3.0, f"load of a 40k-child star took {loaded:.2f}s"
