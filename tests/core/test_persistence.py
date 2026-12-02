"""Tests for atomic writes and the autosave service (M7). No Qt."""

from __future__ import annotations

import os
import random
import subprocess
import sys
import textwrap
import threading
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from gentree.core import persistence
from gentree.core.codec import BsonCodec, decode_document
from gentree.core.commands import AddChildCommand, RenameCommand, UndoStack
from gentree.core.persistence import (
    AutosaveService,
    SaveEvent,
    SaveState,
    atomic_write,
    backup_path,
    read_document,
    tmp_path_for,
)
from gentree.core.schema import FileDict, TreeDocument, TreeEncodeError, dump_document

SRC = Path(__file__).resolve().parents[2] / "src"


def snapshot(*names: str) -> FileDict:
    doc = TreeDocument.new()
    stack = UndoStack(doc.model)
    stack.push(RenameCommand(doc.model.root_id, names[0] if names else ""))
    for name in names[1:]:
        stack.push(AddChildCommand(doc.model.root_id, name))
    return dump_document(doc)


def names_in(path: Path) -> list[str]:
    doc = read_document(path)
    return [doc.model.node(n).name for n in doc.model.iter_preorder()]


class Recorder:
    def __init__(self) -> None:
        self.events: list[SaveEvent] = []
        self.lock = threading.Lock()

    def __call__(self, event: SaveEvent) -> None:
        with self.lock:
            self.events.append(event)

    def states(self) -> list[SaveState]:
        with self.lock:
            return [e.state for e in self.events]


class GatedCodec:
    """BSON codec whose encode blocks until released (to hold the worker busy)."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = 0
        self._inner = BsonCodec()

    def encode(self, snap: Mapping[str, Any]) -> bytes:
        self.calls += 1
        self.entered.set()
        assert self.release.wait(10)
        return self._inner.encode(snap)

    def decode(self, data: bytes) -> FileDict:
        return self._inner.decode(data)


@pytest.fixture
def services() -> Iterator[list[AutosaveService]]:
    """Track services so every test stops its worker thread."""
    created: list[AutosaveService] = []
    yield created
    for s in created:
        s.close(5)


def make(services: list[AutosaveService], path: Path, **kw: Any) -> AutosaveService:
    kw.setdefault("sleep", lambda _s: None)
    service = AutosaveService(path, **kw)
    services.append(service)
    return service


# ------------------------------------------------------------- atomic write
def test_atomic_write_creates_and_replaces(tmp_path: Path) -> None:
    target = tmp_path / "sub" / "a.gtree"
    atomic_write(target, b"one")
    assert target.read_bytes() == b"one"
    atomic_write(target, b"two")
    assert target.read_bytes() == b"two"
    assert not tmp_path_for(target).exists()


def test_atomic_write_uses_tmp_fsync_and_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "a.gtree"
    calls: list[str] = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd: int) -> None:
        calls.append("fsync")
        real_fsync(fd)

    def replace(src: Any, dst: Any) -> None:
        calls.append(f"replace {Path(src).name}->{Path(dst).name}")
        real_replace(src, dst)

    monkeypatch.setattr(persistence.os, "fsync", fsync)
    monkeypatch.setattr(persistence.os, "replace", replace)
    atomic_write(target, b"data")
    assert calls[0] == "fsync"  # file data synced before the rename
    assert calls[1] == "replace a.gtree.tmp->a.gtree"
    if os.name != "nt":
        assert calls[2:] == ["fsync"]  # directory synced after the rename


def test_failed_write_keeps_old_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "a.gtree"
    atomic_write(target, b"old")

    def broken(*_a: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(persistence.os, "replace", broken)
    with pytest.raises(OSError):
        atomic_write(target, b"new")
    assert target.read_bytes() == b"old"


# ------------------------------------------------------------------ service
def test_save_writes_loadable_file(tmp_path: Path, services: list[AutosaveService]) -> None:
    rec = Recorder()
    path = tmp_path / "t.gtree"
    s = make(services, path, on_status=rec)
    snap = snapshot("Root א", "张", "é\n\U0001f469‍\U0001f467")
    s.request_save(snap)
    assert s.flush(5)
    assert decode_document(path.read_bytes()).model.root.name == "Root א"
    assert BsonCodec().decode(path.read_bytes()) == snap
    assert rec.states() == [SaveState.SAVING, SaveState.SAVED]
    assert s.saves_written == 1
    assert s.is_idle()


def test_latest_wins_coalescing(tmp_path: Path, services: list[AutosaveService]) -> None:
    codec = GatedCodec()
    path = tmp_path / "t.gtree"
    s = make(services, path, codec=codec)
    s.request_save(snapshot("first"))
    assert codec.entered.wait(5)  # worker is busy with "first"
    for i in range(20):
        s.request_save(snapshot(f"v{i}"))
    codec.release.set()
    assert s.flush(5)
    assert codec.calls == 2  # "first" and only the latest of the 20
    assert s.saves_written == 2
    assert names_in(path) == ["v19"]


def test_single_worker_thread(tmp_path: Path, services: list[AutosaveService]) -> None:
    before = threading.active_count()
    s = make(services, tmp_path / "t.gtree")
    for i in range(30):
        s.request_save(snapshot(str(i)))
    assert threading.active_count() == before + 1
    assert s.flush(5)


def test_backup_rotated_once_per_session(tmp_path: Path, services: list[AutosaveService]) -> None:
    path = tmp_path / "t.gtree"
    atomic_write(path, BsonCodec().encode(snapshot("pre-session")))
    s = make(services, path)
    s.request_save(snapshot("one"))
    assert s.flush(5)
    assert names_in(backup_path(path)) == ["pre-session"]
    s.request_save(snapshot("two"))
    assert s.flush(5)
    assert names_in(backup_path(path)) == ["pre-session"]  # not rotated again
    assert names_in(path) == ["two"]
    assert s.close(5)
    # a new session backs up the file as it was before that session
    s2 = make(services, path)
    s2.request_save(snapshot("three"))
    assert s2.flush(5)
    assert names_in(backup_path(path)) == ["two"]


def test_no_backup_without_existing_file(tmp_path: Path, services: list[AutosaveService]) -> None:
    path = tmp_path / "t.gtree"
    s = make(services, path)
    s.request_save(snapshot("a"))
    s.request_save(snapshot("b"))
    assert s.flush(5)
    assert not backup_path(path).exists()


def test_retries_with_backoff_then_succeeds(
    tmp_path: Path, services: list[AutosaveService], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = persistence.atomic_write
    failures = {"left": 2}

    def flaky(path: Path, data: bytes) -> None:
        if failures["left"]:
            failures["left"] -= 1
            raise OSError("busy")
        real(path, data)

    monkeypatch.setattr(persistence, "atomic_write", flaky)
    sleeps: list[float] = []
    rec = Recorder()
    path = tmp_path / "t.gtree"
    s = make(services, path, sleep=sleeps.append, on_status=rec, backoff_s=0.1)
    s.request_save(snapshot("x"))
    assert s.flush(5)
    assert sleeps == pytest.approx([0.1, 0.2])
    assert rec.states() == [SaveState.SAVING, SaveState.SAVED]
    assert names_in(path) == ["x"]


def test_gives_up_after_three_retries_and_recovers(
    tmp_path: Path, services: list[AutosaveService], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = persistence.atomic_write
    broken = {"on": True}
    attempts: list[int] = []

    def maybe(path: Path, data: bytes) -> None:
        if broken["on"]:
            attempts.append(1)
            raise PermissionError("read-only volume")
        real(path, data)

    monkeypatch.setattr(persistence, "atomic_write", maybe)
    sleeps: list[float] = []
    rec = Recorder()
    path = tmp_path / "t.gtree"
    s = make(services, path, sleep=sleeps.append, on_status=rec, backoff_s=0.1)
    s.request_save(snapshot("x"))
    assert s.flush(5)
    assert len(attempts) == 4  # first try + 3 retries
    assert sleeps == pytest.approx([0.1, 0.2, 0.4])
    assert rec.states() == [SaveState.SAVING, SaveState.FAILED]
    assert rec.events[-1].error is not None and "read-only volume" in rec.events[-1].error
    assert not path.exists()
    broken["on"] = False
    s.request_save(snapshot("y"))
    assert s.flush(5)
    assert rec.states()[-1] == SaveState.SAVED
    assert names_in(path) == ["y"]


def test_newer_snapshot_supersedes_retry(
    tmp_path: Path, services: list[AutosaveService], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = persistence.atomic_write
    calls = {"n": 0}

    def first_fails(path: Path, data: bytes) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("transient")
        real(path, data)

    holder: list[AutosaveService] = []

    def sleep(_s: float) -> None:
        holder[0].request_save(snapshot("newer"))  # arrives during the backoff

    monkeypatch.setattr(persistence, "atomic_write", first_fails)
    rec = Recorder()
    path = tmp_path / "t.gtree"
    s = make(services, path, sleep=sleep, on_status=rec)
    holder.append(s)
    s.request_save(snapshot("older"))
    assert s.flush(5)
    assert names_in(path) == ["newer"]
    assert SaveState.FAILED not in rec.states()


def test_encode_error_reported_not_crashing(
    tmp_path: Path, services: list[AutosaveService]
) -> None:
    rec = Recorder()
    path = tmp_path / "t.gtree"
    s = make(services, path, on_status=rec)
    bad = snapshot("ok")
    bad["nodes"][0]["name"] = "bad\ud800"
    s.request_save(bad)
    assert s.flush(5)
    assert rec.states() == [SaveState.SAVING, SaveState.FAILED]
    assert not path.exists()
    s.request_save(snapshot("fine"))
    assert s.flush(5)
    assert names_in(path) == ["fine"]


def test_unexpected_codec_error_and_callback_error(
    tmp_path: Path, services: list[AutosaveService]
) -> None:
    class Exploding(BsonCodec):
        def encode(self, snap: Mapping[str, Any]) -> bytes:
            raise RuntimeError("boom")

    def bad_callback(_e: SaveEvent) -> None:
        raise ValueError("ui gone")

    s = make(services, tmp_path / "t.gtree", codec=Exploding(), on_status=bad_callback)
    s.request_save(snapshot("x"))
    assert s.flush(5)
    assert s.last_event is not None and s.last_event.state == SaveState.FAILED
    s.request_save(snapshot("y"))  # the worker is still alive
    assert s.flush(5)


def test_report_failure(tmp_path: Path, services: list[AutosaveService]) -> None:
    rec = Recorder()
    s = make(services, tmp_path / "t.gtree", on_status=rec)
    s.report_failure("cannot encode")
    assert rec.events == [SaveEvent(SaveState.FAILED, tmp_path / "t.gtree", "cannot encode")]


def test_close_flushes_pending(tmp_path: Path) -> None:
    path = tmp_path / "t.gtree"
    s = AutosaveService(path)
    for i in range(5):
        s.request_save(snapshot(f"n{i}"))
    assert s.close(5)
    assert names_in(path) == ["n4"]
    s.request_save(snapshot("late"))  # ignored after close
    assert names_in(path) == ["n4"]
    assert s.close(5)  # idempotent


def test_close_and_flush_time_out(tmp_path: Path) -> None:
    codec = GatedCodec()
    s = AutosaveService(tmp_path / "t.gtree", codec=codec)
    s.request_save(snapshot("stuck"))
    assert codec.entered.wait(5)
    assert not s.flush(0.05)
    assert not s.close(0.05)
    codec.release.set()
    assert s.close(5)


def test_read_document_errors(tmp_path: Path) -> None:
    from gentree.core.schema import InvalidTreeFile

    with pytest.raises(OSError):
        read_document(tmp_path / "missing.gtree")
    junk = tmp_path / "junk.gtree"
    junk.write_bytes(b"\x05\x00\x00")
    with pytest.raises(InvalidTreeFile):
        read_document(junk)


# ------------------------------------------------------------- kill test
WRITER = textwrap.dedent(
    """
    import sys
    from pathlib import Path
    from gentree.core.commands import AddChildCommand, RenameCommand, UndoStack
    from gentree.core.persistence import AutosaveService
    from gentree.core.schema import TreeDocument, dump_document

    path = Path(sys.argv[1])
    doc = TreeDocument.new()
    stack = UndoStack(doc.model)
    service = AutosaveService(path)
    ids = [doc.model.root_id]
    i = 0
    while True:
        i += 1
        cmd = AddChildCommand(ids[i % len(ids)], "\\u05d0\\u5f20 " * (i % 40) + str(i))
        stack.push(cmd)
        ids.append(cmd.node_id)
        stack.push(RenameCommand(doc.model.root_id, f"gen {i}"))
        service.request_save(dump_document(doc))
        if i == 1:
            assert service.flush(5)
            print("ready", flush=True)
    """
)


def test_kill_during_autosave_leaves_loadable_file(tmp_path: Path) -> None:
    """SIGKILL the writer at random moments; the file (and .bak) must always load."""
    path = tmp_path / "kill.gtree"
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(SRC), os.environ.get("PYTHONPATH", "")]),
    }
    rng = random.Random(7)
    generations: list[str] = []
    for _ in range(6):
        proc = subprocess.Popen(
            [sys.executable, "-c", WRITER, str(path)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            assert proc.stdout is not None
            line = proc.stdout.readline()
            assert line.strip() == b"ready", proc.stderr.read() if proc.stderr else b""
            threading.Event().wait(rng.uniform(0.05, 0.4))  # let it write many times
        finally:
            proc.kill()  # SIGKILL on POSIX
            proc.wait(10)
        doc = read_document(path)
        doc.model.check_invariants()
        generations.append(doc.model.root.name)
        if backup_path(path).exists():
            read_document(backup_path(path)).model.check_invariants()
    assert all(g.startswith("gen ") for g in generations)
    assert backup_path(path).exists()  # later sessions rotated the earlier file


def test_dump_encode_error_type() -> None:
    doc = TreeDocument.new()
    UndoStack(doc.model).push(RenameCommand(doc.model.root_id, "x\udc80"))
    with pytest.raises(TreeEncodeError):
        dump_document(doc)


# ------------------------------------------------------------- M8: recent files
def test_recent_files_order_dedupe_limit(tmp_path: Path) -> None:
    from gentree.core.persistence import RecentFiles

    store = tmp_path / "data" / "recent.json"
    recent = RecentFiles(store, limit=3)
    a, b, c, d = (tmp_path / f"{n}.gtree" for n in "abcd")
    for p in (a, b, c):
        recent.add(p)
    assert recent.paths() == [c, b, a]
    recent.add(a)  # re-adding moves to the front, no duplicate
    assert recent.paths() == [a, c, b]
    recent.add(d)  # capped at the limit
    assert recent.paths() == [d, a, c]
    assert RecentFiles(store, limit=3).paths() == [d, a, c]  # persisted
    recent.remove(a)
    assert RecentFiles(store).paths() == [d, c]
    recent.clear()
    assert RecentFiles(store).paths() == []


def test_recent_files_normalizes_and_prunes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gentree.core.persistence import RecentFiles

    monkeypatch.chdir(tmp_path)
    recent = RecentFiles(tmp_path / "recent.json")
    exists = tmp_path / "here.gtree"
    exists.write_bytes(b"x")
    recent.add(Path("here.gtree"))  # relative -> absolute
    recent.add(tmp_path / "gone.gtree")
    assert recent.paths()[1] == tmp_path / "here.gtree"
    assert recent.prune() == [tmp_path / "here.gtree"]
    assert RecentFiles(tmp_path / "recent.json").paths() == [tmp_path / "here.gtree"]


def test_recent_files_bad_store_and_memory_only(tmp_path: Path) -> None:
    from gentree.core.persistence import RecentFiles

    store = tmp_path / "recent.json"
    for content in (b"not json", b'{"a": 1}', b'[1, null, ""]'):
        store.write_bytes(content)
        assert RecentFiles(store).paths() == []
    memory = RecentFiles(None)
    memory.add(tmp_path / "x.gtree")
    assert memory.paths() == [tmp_path / "x.gtree"]
    blocked = tmp_path / "file-not-dir"
    blocked.write_bytes(b"")
    RecentFiles(blocked / "recent.json").add(tmp_path / "y.gtree")  # write error: no raise


def test_lock_path_and_remove_file(tmp_path: Path) -> None:
    from gentree.core.persistence import lock_path_for, remove_file

    p = tmp_path / "fam.gtree"
    assert lock_path_for(p) == tmp_path / "fam.gtree.lock"
    assert remove_file(p)  # missing is fine
    p.write_bytes(b"x")
    assert remove_file(p) and not p.exists()
    assert not remove_file(tmp_path)  # a directory cannot be unlinked


# ------------------------------------------------------------- M9: preferences
def test_preferences_defaults_persist_and_bad_store(tmp_path: Path) -> None:
    from gentree.core.persistence import Preferences

    store = tmp_path / "data" / "preferences.json"
    prefs = Preferences(store)
    assert prefs.animations is True
    assert not store.exists()  # nothing written until something changes
    prefs.animations = False
    assert Preferences(store).animations is False
    prefs.animations = True
    assert Preferences(store).animations is True
    for content in (b"junk", b"[1]", b'{"animations": "yes"}'):
        store.write_bytes(content)
        assert Preferences(store).animations is True
    store.write_bytes(b'{"animations": false, "future": 3}')
    kept = Preferences(store)
    kept.animations = True
    assert b'"future": 3' in store.read_bytes()  # unknown keys preserved
    memory = Preferences(None)
    memory.animations = False
    assert memory.animations is False


def test_same_file(tmp_path: Path) -> None:
    from gentree.core.persistence import same_file

    a = tmp_path / "a.gtree"
    a.write_bytes(b"x")
    link = tmp_path / "link.gtree"
    link.symlink_to(a)
    assert same_file(a, link)
    assert same_file(a, tmp_path / "." / "a.gtree")
    assert not same_file(a, tmp_path / "missing.gtree")
    assert same_file(tmp_path / "m.gtree", tmp_path / "sub" / ".." / "m.gtree")  # fallback
