"""Independent M2 verification tests (tester). Schema + BSON codec."""

from __future__ import annotations

import ast
import copy
import json
import math
import uuid
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

import bson
import pytest
from bson.int64 import Int64
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from gentree import __version__
from gentree.core.codec import BsonCodec, Codec, decode_document, encode_document
from gentree.core.commands import AddChildCommand, RenameCommand, UndoStack
from gentree.core.model import TreeModel
from gentree.core.schema import (
    CURRENT_VERSION,
    MIGRATIONS,
    FileDict,
    InvalidTreeFile,
    TreeDocument,
    TreeEncodeError,
    dump_document,
    load_document,
)

CORE_DIR = Path(__file__).resolve().parents[2] / "src" / "gentree" / "core"
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "unicode_names.json"

ADVERSARIAL_NAMES: dict[str, str] = {
    "arabic": "\u0645\u062d\u0645\u062f \u0639\u0644\u064a",
    "hebrew": "\u05d9\u05e2\u05e7\u05d1 \u05d1\u05df \u05d9\u05e6\u05d7\u05e7",
    "cjk": "\u674e\u5c0f\u9f99 \u7530\u4e2d",
    "cyrillic": "\u041d\u0430\u0442\u0430\u0448\u0430",
    "devanagari": "\u0915\u094d\u0937\u0924\u094d\u0930\u093f\u092f",
    "decomposed": "e\u0301",
    "precomposed": "\u00e9",
    "stacked_marks": "a\u0300\u0301\u0302\u0303",
    "zwj": "\U0001f469\u200d\U0001f4bb \U0001f3f3\ufe0f\u200d\U0001f308",
    "flags": "\U0001f1f5\U0001f1f8",
    "newlines": "a\nb\r\nc\rd\u2028e\u2029f",
    "empty": "",
    "bidi_controls": "\u202eabc\u202c \u2067x\u2069",
    "bom_zwsp": "\ufeff\u200bx",
    "long": "\u05d0" * 20000,
    "nul": "a\x00b",
}


def doc_from_names(names: list[str]) -> tuple[TreeDocument, list[str]]:
    doc = TreeDocument.new(title="T")
    stack = UndoStack(doc.model)
    ids: list[str] = []
    for name in names:
        cmd = AddChildCommand(doc.model.root_id, name)
        assert stack.push(cmd)
        ids.append(cmd.node_id)
    return doc, ids


def structure(model: TreeModel) -> list[tuple[str, str, str | None, list[str]]]:
    return [(n.id, n.name, n.parent_id, list(n.children)) for n in model.nodes()]


def rt(doc: TreeDocument) -> TreeDocument:
    return decode_document(encode_document(doc))


def raw_valid() -> FileDict:
    doc, ids = doc_from_names(["a", "b"])
    UndoStack(doc.model).push(AddChildCommand(ids[0], "c"))
    return copy.deepcopy(dump_document(doc))


def assert_invalid(raw: object) -> str:
    with pytest.raises(InvalidTreeFile) as info:
        load_document(raw)
    msg = str(info.value)
    assert msg.strip()
    for leak in ("Traceback", "KeyError", "TypeError", "AttributeError", "object at 0x"):
        assert leak not in msg
    return msg


# ------------------------------------------------------------ document shape
def test_top_level_fields_exactly_per_spec() -> None:
    raw = dump_document(raw_doc := doc_from_names(["x"])[0])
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
    assert raw["format"] == "gentree"
    assert raw["version"] == 1 and type(raw["version"]) is int
    assert raw["app_version"] == __version__
    assert raw["root_id"] == raw_doc.model.root_id
    assert set(raw["view"]) == {"zoom", "center_x", "center_y"}
    for key in ("created", "modified"):
        assert isinstance(raw[key], str)
        datetime.fromisoformat(raw[key])
    for entry in raw["nodes"]:
        assert set(entry) == {"id", "name", "parent_id", "order"}


def test_bson_bytes_decode_to_spec_types_with_plain_bson() -> None:
    doc, _ = doc_from_names(["a", "b"])
    plain = bson.decode(encode_document(doc))
    assert plain["format"] == "gentree"
    assert isinstance(plain["nodes"], list)
    assert isinstance(plain["created"], str)  # ISO string, not BSON datetime
    root_entries = [e for e in plain["nodes"] if e["parent_id"] is None]
    assert len(root_entries) == 1 and root_entries[0]["order"] == 0


def test_positions_never_persisted() -> None:
    doc, ids = doc_from_names(["a"])
    for n in doc.model.nodes():
        n.x, n.y, n.w, n.h = 111.0, 222.0, 333.0, 44.0
    data = encode_document(doc)
    plain = bson.decode(data)
    for entry in plain["nodes"]:
        assert not {"x", "y", "w", "h", "pos", "position"} & set(entry)
    back = decode_document(data)
    n = back.model.node(ids[0])
    assert (n.x, n.y, n.w, n.h) != (111.0, 222.0, 333.0, 44.0)


# -------------------------------------------------------------- unicode
@pytest.mark.parametrize("key", sorted(ADVERSARIAL_NAMES))
def test_adversarial_name_roundtrip_exact(key: str) -> None:
    name = ADVERSARIAL_NAMES[key]
    doc, ids = doc_from_names([name])
    UndoStack(doc.model).push(RenameCommand(doc.model.root_id, name))
    back = rt(doc)
    for nid in (ids[0], doc.model.root_id):
        got = back.model.node(nid).name
        assert got == name
        assert [ord(c) for c in got] == [ord(c) for c in name]


def test_decomposed_and_precomposed_siblings_stay_distinct() -> None:
    doc, ids = doc_from_names(["e\u0301", "\u00e9", "e\u0301"])
    back = rt(doc)
    names = [back.model.node(i).name for i in ids]
    assert names == ["e\u0301", "\u00e9", "e\u0301"]
    assert len(names[0]) == 2 and len(names[1]) == 1


def test_unicode_title_roundtrip() -> None:
    doc, _ = doc_from_names([])
    doc.title = (
        "\u0634\u062c\u0631\u0629 \u05e2\u05e5 \u5bb6\u8c31 e\u0301\n"
        "\U0001f468\u200d\U0001f469"
    )
    assert rt(doc).title == doc.title


def test_fixture_names_all_roundtrip_together() -> None:
    names = list(json.loads(FIXTURE.read_text(encoding="utf-8")).values())
    doc, ids = doc_from_names(names)
    back = rt(doc)
    assert [back.model.node(i).name for i in ids] == names


@pytest.mark.parametrize("bad", ["\ud800", "x\udfff", "\udc00\ud800"])
def test_lone_surrogate_title_rejected_cleanly(bad: str) -> None:
    doc, _ = doc_from_names([])
    doc.title = bad
    with pytest.raises(TreeEncodeError):
        encode_document(doc)


@settings(max_examples=150, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(st.text(st.characters(blacklist_categories=("Cs",))), min_size=1, max_size=8))
def test_hypothesis_names_exact(names: list[str]) -> None:
    doc, ids = doc_from_names(names)
    back = rt(doc)
    assert [back.model.node(i).name for i in ids] == names


# ------------------------------------------- child order + no aliasing
@settings(max_examples=120, suppress_health_check=[HealthCheck.too_slow])
@given(
    st.lists(
        st.tuples(st.integers(min_value=0, max_value=10**6), st.integers(0, 10**6)),
        min_size=0,
        max_size=60,
    )
)
def test_random_inserts_with_indices_preserve_order(ops: list[tuple[int, int]]) -> None:
    model = TreeModel()
    stack = UndoStack(model)
    ids = [model.root_id]
    for i, (p, idx) in enumerate(ops):
        parent = ids[p % len(ids)]
        k = len(model.children_of(parent))
        cmd = AddChildCommand(parent, f"n{i}", index=idx % (k + 1))
        assert stack.push(cmd)
        ids.append(cmd.node_id)
    doc = TreeDocument(model=model)
    back = rt(doc)
    assert structure(back.model) == structure(model)
    back.model.check_invariants()


def test_wide_tree_100_children_order() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    for i in range(100):
        # always insert at front so order is reverse of creation
        stack.push(AddChildCommand(model.root_id, str(i), index=0))
    back = rt(TreeDocument(model=model))
    assert [back.model.node(c).name for c in back.model.root.children] == [
        str(i) for i in reversed(range(100))
    ]


def test_deep_tree_3000_levels() -> None:
    model = TreeModel()
    stack = UndoStack(model)
    parent = model.root_id
    for i in range(3000):
        cmd = AddChildCommand(parent, str(i))
        stack.push(cmd)
        parent = cmd.node_id
    back = rt(TreeDocument(model=model))
    assert back.model.depth(parent) == 3000
    assert structure(back.model) == structure(model)


def test_decoded_tree_is_fresh_object_no_aliasing() -> None:
    doc, ids = doc_from_names(["a", "b"])
    snapshot = dump_document(doc)
    back = load_document(snapshot)
    assert back.model is not doc.model
    for nid in doc.model:
        assert back.model.node(nid) is not doc.model.node(nid)
        assert back.model.node(nid).children is not doc.model.node(nid).children
    assert back.view is not doc.view
    # Mutating the loaded tree must not touch the original or the snapshot.
    before = structure(doc.model)
    snap_before = copy.deepcopy(snapshot)
    UndoStack(back.model).push(AddChildCommand(ids[0], "new"))
    UndoStack(back.model).push(RenameCommand(ids[1], "renamed"))
    back.view.zoom = 2.5
    assert structure(doc.model) == before
    assert snapshot == snap_before
    assert doc.view.zoom == 1.0


def test_two_loads_of_same_snapshot_are_independent() -> None:
    snap = raw_valid()
    a = load_document(snap)
    b = load_document(snap)
    UndoStack(a.model).push(AddChildCommand(a.model.root_id, "only in a"))
    assert len(b.model) == len(a.model) - 1


def test_snapshot_not_aliased_to_model() -> None:
    doc, ids = doc_from_names(["a"])
    snap = dump_document(doc)
    UndoStack(doc.model).push(RenameCommand(ids[0], "changed"))
    UndoStack(doc.model).push(AddChildCommand(ids[0], "kid"))
    doc.view.zoom = 3.0
    names = {e["id"]: e["name"] for e in snap["nodes"]}
    assert names[ids[0]] == "a"
    assert len(snap["nodes"]) == 2
    assert snap["view"]["zoom"] == 1.0


def test_loaded_model_emits_to_new_observers_only() -> None:
    doc, ids = doc_from_names(["a"])
    seen: list[object] = []
    doc.model.changed.connect(seen.append)
    back = rt(doc)
    UndoStack(back.model).push(RenameCommand(ids[0], "z"))
    assert seen == []


def test_encode_deterministic_and_reencode_stable() -> None:
    doc, _ = doc_from_names(["\u05d0", "b", "e\u0301"])
    a = encode_document(doc)
    assert encode_document(doc) == a
    assert encode_document(decode_document(a)) == a


# -------------------------------------------- load from real files on disk
def test_file_roundtrip_on_disk(tmp_path: Path) -> None:
    doc, _ = doc_from_names(list(ADVERSARIAL_NAMES.values()))
    path = tmp_path / "tree.gtree"
    path.write_bytes(encode_document(doc))
    back = decode_document(path.read_bytes())
    assert structure(back.model) == structure(doc.model)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x00",
        b"\x05\x00\x00\x00",
        b'{"format": "gentree", "version": 1}',
        b"PK\x03\x04" + b"\x00" * 40,
        b"\xff" * 64,
        "\u05d0\u05d1\u05d2".encode(),
    ],
)
def test_wrong_format_bytes(data: bytes) -> None:
    with pytest.raises(InvalidTreeFile):
        decode_document(data)


def test_every_truncation_and_bitflip_of_unicode_file() -> None:
    doc, _ = doc_from_names(["\u0645", "\u05d0", "e\u0301", "\U0001f468\u200d\U0001f469"])
    data = encode_document(doc)
    for cut in range(len(data)):
        with pytest.raises(InvalidTreeFile):
            decode_document(data[:cut])
    # Single-byte corruption: either a clean error or a fully valid tree.
    for i in range(len(data)):
        mutated = bytearray(data)
        mutated[i] ^= 0xFF
        try:
            back = decode_document(bytes(mutated))
        except InvalidTreeFile as exc:
            assert str(exc)
        else:
            back.model.check_invariants()


def test_json_codec_rejected_by_bson_codec() -> None:
    raw = raw_valid()
    with pytest.raises(InvalidTreeFile):
        decode_document(json.dumps(raw).encode())


# ------------------------------------------------------- validation details
def test_child_listed_before_parent_in_nodes_list() -> None:
    raw = raw_valid()
    expected = structure(load_document(raw).model)
    raw["nodes"].reverse()
    doc = load_document(raw)
    assert structure(doc.model) == expected


def test_int64_fields_accepted() -> None:
    raw = raw_valid()
    raw["version"] = Int64(1)
    for e in raw["nodes"]:
        e["order"] = Int64(e["order"])
    data = bson.encode(raw)
    doc = decode_document(data)
    assert len(doc.model) == 4


def test_cycle_detached_from_root_rejected() -> None:
    raw = raw_valid()
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    raw["nodes"] += [
        {"id": a, "name": "a", "parent_id": b, "order": 0},
        {"id": b, "name": "b", "parent_id": a, "order": 0},
    ]
    assert_invalid(raw)


def test_root_with_parent_pointing_into_tree_rejected() -> None:
    raw = raw_valid()
    leaf = next(e["id"] for e in raw["nodes"] if e["name"] == "c")
    for e in raw["nodes"]:
        if e["parent_id"] is None:
            e["parent_id"] = leaf
    assert_invalid(raw)


def test_parent_id_empty_string_rejected() -> None:
    raw = raw_valid()
    raw["nodes"][1]["parent_id"] = ""
    assert_invalid(raw)


@pytest.mark.parametrize("ts", ["2024-02-30T00:00:00", "yesterday", "", "12:00", "2024-13-01"])
def test_bad_timestamps_rejected(ts: str) -> None:
    for key in ("created", "modified"):
        raw = raw_valid()
        raw[key] = ts
        assert_invalid(raw)


def test_bson_datetime_timestamp_rejected() -> None:
    raw = raw_valid()
    raw["created"] = datetime(2024, 1, 1)
    assert_invalid(bson.decode(bson.encode(raw)))


@pytest.mark.parametrize("zoom", [0, -1, math.nan, math.inf, True, "1"])
def test_bad_zoom_rejected(zoom: object) -> None:
    raw = raw_valid()
    raw["view"]["zoom"] = zoom
    assert_invalid(raw)


@pytest.mark.parametrize("version", [0, -1, 1.0, "1", None, True, [1]])
def test_bad_versions(version: object) -> None:
    raw = raw_valid()
    raw["version"] = version
    assert_invalid(raw)


def test_failed_load_never_partial() -> None:
    raw = raw_valid()
    raw["nodes"].append({"id": "not-a-uuid", "name": "x", "parent_id": raw["root_id"], "order": 9})
    with pytest.raises(InvalidTreeFile) as info:
        load_document(raw)
    # nothing returned; error is a clean exception, no doc attribute leaks
    assert not hasattr(info.value, "document")


def test_load_accepts_any_mapping() -> None:
    class RO(Mapping[str, Any]):
        def __init__(self, d: dict[str, Any]) -> None:
            self._d = d

        def __getitem__(self, k: str) -> Any:
            return self._d[k]

        def __iter__(self):  # type: ignore[no-untyped-def]
            return iter(self._d)

        def __len__(self) -> int:
            return len(self._d)

    doc = load_document(RO(raw_valid()))
    assert len(doc.model) == 4


# ----------------------------------------------------------- newer versions
def test_newer_version_read_only_warning_and_full_tree() -> None:
    raw = raw_valid()
    raw["version"] = CURRENT_VERSION + 1
    raw["future_field"] = {"anything": [1, 2]}
    for e in raw["nodes"]:
        e["future_node_field"] = "x"
    doc = decode_document(bson.encode(raw))
    assert doc.read_only is True
    assert doc.warnings and all(isinstance(w, str) and w for w in doc.warnings)
    assert "newer" in " ".join(doc.warnings).lower()
    assert len(doc.model) == 4


def test_huge_newer_version() -> None:
    raw = raw_valid()
    raw["version"] = Int64(2**62)
    doc = decode_document(bson.encode(raw))
    assert doc.read_only


def test_newer_version_does_not_run_migrations(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[int] = []

    def step(r: FileDict) -> FileDict:
        called.append(1)
        return {**r, "version": r["version"] + 1}

    monkeypatch.setitem(MIGRATIONS, CURRENT_VERSION + 1, step)
    raw = raw_valid()
    raw["version"] = CURRENT_VERSION + 1
    load_document(raw)
    assert called == []


def test_current_version_writable_no_warnings() -> None:
    doc = load_document(raw_valid())
    assert doc.read_only is False and doc.warnings == []


# -------------------------------------------------------------- codec protocol
class JsonCodec:
    def encode(self, snapshot: Mapping[str, Any]) -> bytes:
        return json.dumps(snapshot, ensure_ascii=False).encode("utf-8")

    def decode(self, data: bytes) -> FileDict:
        try:
            out = json.loads(data.decode("utf-8"))
        except ValueError:
            raise InvalidTreeFile("bad") from None
        assert isinstance(out, dict)
        return out


def test_codec_protocol_is_pluggable() -> None:
    codec: Codec = JsonCodec()
    doc, _ = doc_from_names(["\u05d0", "e\u0301"])
    back = decode_document(encode_document(doc, codec), codec)
    assert structure(back.model) == structure(doc.model)
    bson_codec: Codec = BsonCodec()
    assert decode_document(encode_document(doc, bson_codec), bson_codec).model.root_id == (
        doc.model.root_id
    )


def test_new_document_is_single_empty_root() -> None:
    doc = TreeDocument.new()
    raw = dump_document(doc)
    assert len(raw["nodes"]) == 1
    assert raw["nodes"][0]["name"] == "" and raw["nodes"][0]["parent_id"] is None
    assert doc.read_only is False


# -------------------------------------------------------------- architecture
def test_no_qt_and_no_file_io_in_m2_core_modules() -> None:
    for mod in ("schema.py", "codec.py"):
        tree = ast.parse((CORE_DIR / mod).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    assert node.func.id != "open", f"file I/O in {mod}"
                continue
            for n in names:
                root = n.split(".")[0]
                assert root not in {"PySide6", "PyQt5", "PyQt6", "shiboken6", "os", "threading"}
