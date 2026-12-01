"""Independent M7 verification tests (tester): atomic write, autosave service, kill tests.

Everything writes under ``tmp_path`` only. No Qt is imported here.
"""

from __future__ import annotations

import ast
import os
import random
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from gentree.core import persistence
from gentree.core.codec import BsonCodec, decode_document, encode_document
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
from gentree.core.schema import FileDict, TreeDocument, dump_document

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
PKG = SRC / "gentree"


# ----------------------------------------------------------------- helpers
def tree_state(doc: TreeDocument) -> list[tuple[str, str, str | None, list[str]]]:
    return [(n.id, n.name, n.parent_id, list(n.children)) for n in doc.model.nodes()]


def make_doc(n: int = 5, seed: int = 1) -> tuple[TreeDocument, UndoStack]:
    doc = TreeDocument.new()
    undo = UndoStack(doc.model)
    rng = random.Random(seed)
    ids = [doc.model.root_id]
    undo.push(RenameCommand(ids[0], "root \u0645"))
    for i in range(n):
        cmd = AddChildCommand(rng.choice(ids), f"n{i} \u05d0 e\u0301")
        undo.push(cmd)
        ids.append(cmd.node_id)
    return doc, undo


class GatedCodec(BsonCodec):
    """Blocks in encode until released; counts encodes."""

    def __init__(self) -> None:
        self.gate = threading.Event()
        self.entered = threading.Event()
        self.encoded: list[FileDict] = []

    def encode(self, doc: FileDict) -> bytes:
        self.entered.set()
        assert self.gate.wait(10)
        self.encoded.append(doc)
        return super().encode(doc)


class Events:
    def __init__(self) -> None:
        self.items: list[SaveEvent] = []
        self.threads: set[int] = set()

    def __call__(self, ev: SaveEvent) -> None:
        self.items.append(ev)
        self.threads.add(threading.get_ident())

    def states(self) -> list[SaveState]:
        return [e.state for e in self.items]


# ------------------------------------------------------------ atomic write
def test_atomic_write_order_fsync_then_replace_then_dir_fsync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd: int) -> None:
        import stat

        mode = os.fstat(fd).st_mode
        calls.append("fsync-dir" if stat.S_ISDIR(mode) else "fsync-file")
        real_fsync(fd)

    def replace(a: Any, b: Any) -> None:
        calls.append("replace")
        assert Path(a) == tmp_path_for(Path(b))
        real_replace(a, b)

    monkeypatch.setattr(persistence.os, "fsync", fsync)
    monkeypatch.setattr(persistence.os, "replace", replace)
    target = tmp_path / "deep" / "x.gtree"
    atomic_write(target, b"data")
    assert target.read_bytes() == b"data"
    assert calls == ["fsync-file", "replace", "fsync-dir"]
    assert not tmp_path_for(target).exists()


def test_atomic_write_failure_keeps_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc, _ = make_doc()
    target = tmp_path / "t.gtree"
    old = encode_document(doc)
    target.write_bytes(old)

    def boom(a: Any, b: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(persistence.os, "replace", boom)
    with pytest.raises(OSError):
        atomic_write(target, b"new garbage")
    assert target.read_bytes() == old
    read_document(target).model.check_invariants()


# ----------------------------------------------------------------- service
def test_single_worker_thread_and_status_off_ui_thread(tmp_path: Path) -> None:
    doc, _ = make_doc()
    ev = Events()
    before = {t.name for t in threading.enumerate()}
    svc = AutosaveService(tmp_path / "a.gtree", on_status=ev)
    for _ in range(50):
        svc.request_save(dump_document(doc))
    workers = [t for t in threading.enumerate() if t.name == "gentree-autosave"]
    assert len(workers) == 1 + sum(1 for n in before if n == "gentree-autosave")
    assert svc.close(5)
    assert threading.get_ident() not in ev.threads
    assert decode_document((tmp_path / "a.gtree").read_bytes()).model.root_id == doc.model.root_id


def test_latest_wins_coalescing(tmp_path: Path) -> None:
    doc, undo = make_doc()
    codec = GatedCodec()
    path = tmp_path / "c.gtree"
    svc = AutosaveService(path, codec)
    svc.request_save(dump_document(doc))
    assert codec.entered.wait(5)  # worker busy with snapshot 0
    for i in range(30):
        undo.push(RenameCommand(doc.model.root_id, f"gen {i}"))
        svc.request_save(dump_document(doc))
    codec.gate.set()
    assert svc.flush(5)
    assert len(codec.encoded) == 2  # the in-flight one + only the newest pending
    assert read_document(path).model.root.name == "gen 29"
    assert svc.saves_written == 2
    svc.close()


def test_snapshot_is_immutable_after_request(tmp_path: Path) -> None:
    doc, undo = make_doc(8)
    codec = GatedCodec()
    path = tmp_path / "s.gtree"
    svc = AutosaveService(path, codec)
    expected = tree_state(doc)
    svc.request_save(dump_document(doc))
    assert codec.entered.wait(5)
    # Mutate the model (names, structure) before the worker encodes.
    root = doc.model.root_id
    undo.push(RenameCommand(root, "MUTATED"))
    undo.push(AddChildCommand(root, "new"))
    doc.title = "changed"
    codec.gate.set()
    assert svc.close(5)
    back = read_document(path)
    assert tree_state(back) == expected
    assert back.title != "changed"


def test_retry_three_times_with_backoff_then_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc, _ = make_doc()
    sleeps: list[float] = []
    fails = {"n": 3}
    real = persistence.atomic_write

    def flaky(path: Path, data: bytes) -> None:
        if fails["n"] > 0:
            fails["n"] -= 1
            raise OSError("transient")
        real(path, data)

    monkeypatch.setattr(persistence, "atomic_write", flaky)
    ev = Events()
    svc = AutosaveService(tmp_path / "r.gtree", on_status=ev, sleep=sleeps.append)
    svc.request_save(dump_document(doc))
    assert svc.close(5)
    assert sleeps == pytest.approx([0.2, 0.4, 0.8])
    assert ev.states()[-1] == SaveState.SAVED
    assert SaveState.FAILED not in ev.states()


def test_retry_exhausted_reports_failure_and_worker_survives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc, undo = make_doc()
    path = tmp_path / "f.gtree"
    calls = {"n": 0}
    real = persistence.atomic_write
    broken = {"on": True}

    def failing(p: Path, data: bytes) -> None:
        calls["n"] += 1
        if broken["on"]:
            raise OSError("permanent")
        real(p, data)

    monkeypatch.setattr(persistence, "atomic_write", failing)
    ev = Events()
    svc = AutosaveService(path, on_status=ev, sleep=lambda s: None)
    svc.request_save(dump_document(doc))
    assert svc.flush(5)
    assert calls["n"] == 4  # 1 + 3 retries
    assert ev.states()[-1] == SaveState.FAILED
    assert not path.exists()
    broken["on"] = False
    undo.push(RenameCommand(doc.model.root_id, "after"))
    svc.request_save(dump_document(doc))
    assert svc.close(5)
    assert ev.states()[-1] == SaveState.SAVED
    assert read_document(path).model.root.name == "after"


def test_encode_error_not_retried(tmp_path: Path) -> None:
    class Bad(BsonCodec):
        n = 0

        def encode(self, doc: FileDict) -> bytes:
            Bad.n += 1
            raise ValueError("cannot encode")

    ev = Events()
    svc = AutosaveService(tmp_path / "e.gtree", Bad(), on_status=ev, sleep=lambda s: None)
    doc, _ = make_doc()
    svc.request_save(dump_document(doc))
    assert svc.close(5)
    assert Bad.n == 1
    assert ev.states()[-1] == SaveState.FAILED


def test_backup_rotated_once_per_session(tmp_path: Path) -> None:
    path = tmp_path / "b.gtree"
    doc, undo = make_doc()
    svc = AutosaveService(path)
    svc.request_save(dump_document(doc))
    assert svc.close(5)
    assert not backup_path(path).exists()  # nothing to back up the first time
    session1 = path.read_bytes()

    svc2 = AutosaveService(path)
    for i in range(5):
        undo.push(RenameCommand(doc.model.root_id, f"s2 {i}"))
        svc2.request_save(dump_document(doc))
        assert svc2.flush(5)
    assert svc2.close(5)
    assert backup_path(path).read_bytes() == session1  # pre-session copy, kept all session
    session2 = path.read_bytes()

    svc3 = AutosaveService(path)
    undo.push(RenameCommand(doc.model.root_id, "s3"))
    svc3.request_save(dump_document(doc))
    assert svc3.close(5)
    assert backup_path(path).read_bytes() == session2


def test_invalid_existing_file_is_backed_up_not_lost(tmp_path: Path) -> None:
    path = tmp_path / "corrupt.gtree"
    path.write_bytes(b"\x00garbage")
    doc, _ = make_doc()
    svc = AutosaveService(path)
    svc.request_save(dump_document(doc))
    assert svc.close(5)
    assert backup_path(path).read_bytes() == b"\x00garbage"
    read_document(path).model.check_invariants()


def test_close_times_out_on_stuck_write(tmp_path: Path) -> None:
    codec = GatedCodec()
    svc = AutosaveService(tmp_path / "stuck.gtree", codec)
    doc, _ = make_doc()
    svc.request_save(dump_document(doc))
    assert codec.entered.wait(5)
    t0 = time.monotonic()
    assert svc.close(0.3) is False
    assert time.monotonic() - t0 < 2.0
    svc.request_save(dump_document(doc))  # ignored after close, no exception
    codec.gate.set()


def test_flush_waits_for_pending(tmp_path: Path) -> None:
    path = tmp_path / "fl.gtree"
    doc, undo = make_doc()
    svc = AutosaveService(path)
    for i in range(20):
        undo.push(RenameCommand(doc.model.root_id, f"v{i}"))
        svc.request_save(dump_document(doc))
        assert svc.flush(5)
        assert read_document(path).model.root.name == f"v{i}"
    assert svc.close(5)


# ------------------------------------------------------------ architecture
def test_no_qt_in_core_persistence() -> None:
    tree = ast.parse((PKG / "core" / "persistence.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(("PySide", "PyQt", "shiboken"))
        if isinstance(node, ast.Import):
            for a in node.names:
                assert not a.name.startswith(("PySide", "PyQt", "shiboken"))


def test_request_save_called_only_in_controller_request_save() -> None:
    for path in PKG.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(fn):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"request_save", "_request_save"}
                ):
                    where = (path.relative_to(PKG).as_posix(), fn.name, node.func.attr)
                    assert where in {
                        ("controller.py", "_request_save", "request_save"),
                        ("controller.py", "_run_pipeline", "_request_save"),
                    }, where
    # Nothing outside persistence.py writes files.
    for path in PKG.rglob("*.py"):
        if path.name == "persistence.py":
            continue
        text = path.read_text(encoding="utf-8")
        assert "atomic_write" not in text, path.name


# --------------------------------------------------------------- kill tests
WRITER = textwrap.dedent(
    """
    import os, random, sys, time
    from pathlib import Path
    from gentree.core import persistence
    from gentree.core.commands import AddChildCommand, RenameCommand, UndoStack
    from gentree.core.persistence import AutosaveService
    from gentree.core.schema import TreeDocument, dump_document

    path = Path(sys.argv[1])
    mode = sys.argv[2]
    seed = int(sys.argv[3])
    rng = random.Random(seed)

    if mode in ("bak", "replace"):
        real_replace = os.replace

        def slow_replace(a, b):
            name = Path(b).name
            if (mode == "bak") == name.endswith(".bak"):
                print("WINDOW " + name, flush=True)
                time.sleep(5)
            real_replace(a, b)

        persistence.os.replace = slow_replace

    doc = TreeDocument.new()
    undo = UndoStack(doc.model)
    ids = [doc.model.root_id]
    names = ["\\u0645\\u062d\\u0645\\u062f", "\\u5f20", "e\\u0301", "x" * 200, "a\\nb"]
    for i in range(int(sys.argv[4])):
        cmd = AddChildCommand(rng.choice(ids), names[i % len(names)] + str(i))
        undo.push(cmd)
        ids.append(cmd.node_id)
    svc = AutosaveService(path)
    print("ready", flush=True)
    gen = 0
    while True:
        gen += 1
        undo.push(RenameCommand(doc.model.root_id, f"gen {seed} {gen}"))
        cmd = AddChildCommand(rng.choice(ids), f"k{gen}")
        undo.push(cmd)
        ids.append(cmd.node_id)
        svc.request_save(dump_document(doc))
        time.sleep(rng.uniform(0, 0.002))
    """
)


def _env() -> dict[str, str]:
    return {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(SRC), os.environ.get("PYTHONPATH", "")]),
    }


def _start(path: Path, mode: str, seed: int, size: int) -> subprocess.Popen[bytes]:
    proc = subprocess.Popen(
        [sys.executable, "-c", WRITER, str(path), mode, str(seed), str(size)],
        env=_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdout is not None
    line = proc.stdout.readline()
    if line.strip() != b"ready":
        proc.kill()
        err = proc.stderr.read() if proc.stderr else b""
        raise AssertionError(err.decode(errors="replace"))
    return proc


def _kill(proc: subprocess.Popen[bytes]) -> None:
    proc.send_signal(signal.SIGKILL)
    proc.wait(10)
    if proc.stdout:
        proc.stdout.close()
    if proc.stderr:
        proc.stderr.close()


def _check_loadable(path: Path) -> TreeDocument:
    doc = read_document(path)
    doc.model.check_invariants()
    return doc


@pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL")
def test_harsh_random_kills_large_tree(tmp_path: Path) -> None:
    path = tmp_path / "kill.gtree"
    rng = random.Random(2026)
    sizes: list[int] = []
    for i in range(15):
        size = rng.choice([50, 500, 2000])
        proc = _start(path, "plain", i, size)
        try:
            time.sleep(rng.uniform(0.0, 0.5))
        finally:
            _kill(proc)
        if path.exists():
            doc = _check_loadable(path)
            sizes.append(len(doc.model))
        if backup_path(path).exists():
            _check_loadable(backup_path(path))
    assert sizes, "the writer never produced a file"
    assert backup_path(path).exists()


@pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL")
@pytest.mark.parametrize("mode", ["bak", "replace"])
def test_kill_inside_replace_window(tmp_path: Path, mode: str) -> None:
    """SIGKILL exactly between the fsynced .tmp and os.replace (for the .bak copy
    or for the main file). Target and backup must still load; the session's
    previous good file must be intact."""
    path = tmp_path / "w.gtree"
    # Session 0: produce a good file to back up.
    proc = _start(path, "plain", 99, 20)
    deadline = time.monotonic() + 10
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.05)
    _kill(proc)
    before = _check_loadable(path)
    before_bytes = path.read_bytes()

    proc = _start(path, mode, 7, 200)
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().decode()
        assert line.startswith("WINDOW"), line
        expected_name = path.name + (".bak" if mode == "bak" else "")
        assert line.split()[1] == expected_name
        # The tmp file is complete and fsynced; replace has not happened yet.
        tmp = tmp_path_for(path if mode == "replace" else backup_path(path))
        assert tmp.exists()
    finally:
        _kill(proc)
    after = _check_loadable(path)
    if mode == "bak":
        # killed before the backup landed: main file untouched, no .bak yet
        assert path.read_bytes() == before_bytes
        assert not backup_path(path).exists()
        assert tree_state(after) == tree_state(before)
    else:
        # backup landed; main file is still the previous complete version
        assert backup_path(path).read_bytes() == before_bytes
        assert path.read_bytes() == before_bytes
    # A leftover .tmp never breaks the next session.
    proc = _start(path, "plain", 8, 10)
    deadline = time.monotonic() + 10
    while path.read_bytes() == before_bytes and time.monotonic() < deadline:
        time.sleep(0.01)
    _kill(proc)
    _check_loadable(path)
    _check_loadable(backup_path(path))
