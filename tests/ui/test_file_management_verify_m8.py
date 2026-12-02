"""Independent M8 verification tests (tester): file management, offscreen.

Every file lives under ``tmp_path``; dialogs are scripted fakes (nothing modal is
shown); the recent list is a JSON file under ``tmp_path``.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QLockFile, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QWidget
from pytestqt.qtbot import QtBot

from gentree.core import persistence
from gentree.core.codec import BsonCodec
from gentree.core.commands import AddChildCommand, RenameCommand, UndoStack
from gentree.core.persistence import RecentFiles, backup_path, lock_path_for, read_document
from gentree.core.schema import TreeDocument, dump_document
from gentree.ui.main_window import (
    READ_ONLY_LOCKED,
    READ_ONLY_NEWER,
    STATUS_FAILED,
    STATUS_SAVED,
    FileDialogs,
    MainWindow,
)

NOMOD = Qt.KeyboardModifier.NoModifier
SRC = Path(__file__).resolve().parents[2] / "src"


class Dialogs(FileDialogs):
    """Scripted dialogs. Running out of scripted answers is a test failure."""

    def __init__(self) -> None:
        self.open_answers: list[Path | None] = []
        self.save_answers: list[Path | None] = []
        self.confirm_answers: list[bool] = []
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.confirms: list[str] = []
        self.save_prompts = 0

    def open_path(self, parent: QWidget, start: Path | None) -> Path | None:
        assert self.open_answers, "unexpected Open dialog"
        return self.open_answers.pop(0)

    def save_path(self, parent: QWidget, suggested: Path | None) -> Path | None:
        self.save_prompts += 1
        assert self.save_prompts <= 5, "Save As dialog shown again and again"
        assert self.save_answers, "unexpected Save As dialog"
        return self.save_answers.pop(0)

    def error(self, parent: QWidget, title: str, text: str) -> None:
        self.errors.append(text)

    def warning(self, parent: QWidget, title: str, text: str) -> None:
        self.warnings.append(text)

    def confirm(self, parent: QWidget, title: str, text: str) -> bool:
        self.confirms.append(text)
        assert self.confirm_answers, "unexpected confirmation"
        return self.confirm_answers.pop(0)


@pytest.fixture(autouse=True)
def _no_lock_files_left(tmp_path: Path) -> Iterator[None]:
    """After every test (windows closed by qtbot) no *.lock may remain in tmp_path."""
    yield
    QApplication.processEvents()
    for w in QApplication.topLevelWidgets():
        if isinstance(w, MainWindow):
            w.close()
    left = [p for p in tmp_path.rglob("*.lock") if not p.name.startswith("held-")]
    assert left == [], f"lock files left behind: {left}"


def win(
    qtbot: QtBot,
    data: Path,
    document: TreeDocument | None = None,
    path: Path | None = None,
) -> MainWindow:
    untitled = data / "untitled.gtree"
    w = MainWindow(
        document,
        autosave_path=path or untitled,
        untitled_path=untitled,
        recent=RecentFiles(data / "recent.json"),
        dialogs=Dialogs(),
    )
    qtbot.addWidget(w)
    w.resize(900, 600)
    w.show()
    qtbot.waitExposed(w)
    w.activateWindow()
    return w


def dlg(w: MainWindow) -> Dialogs:
    assert isinstance(w.dialogs, Dialogs)
    return w.dialogs


def write_tree(path: Path, *names: str, version: int | None = None) -> bytes:
    doc = TreeDocument.new()
    stack = UndoStack(doc.model)
    stack.push(RenameCommand(doc.model.root_id, names[0]))
    for name in names[1:]:
        stack.push(AddChildCommand(doc.model.root_id, name))
    snap = dump_document(doc)
    if version is not None:
        snap["version"] = version
    path.parent.mkdir(parents=True, exist_ok=True)
    data = BsonCodec().encode(snap)
    path.write_bytes(data)
    return data


def names_in(path: Path) -> list[str]:
    return sorted(n.name for n in read_document(path).model.nodes())


def model_names(w: MainWindow) -> list[str]:
    return sorted(n.name for n in w.controller.document.model.nodes())


def key_event_args(ch: str) -> tuple[int, Qt.KeyboardModifier]:
    """The real key code (and Shift) a keyboard sends for ``ch``.

    Printable ASCII has a Qt key code (letters use the upper-case code, Space is
    Key_Space); other characters (RTL, CJK, combining marks...) are sent as
    text-only events (key 0), as an input method would.
    """
    if len(ch) == 1 and " " <= ch <= "~":
        shift = ch.isalpha() and ch.isupper()
        mods = Qt.KeyboardModifier.ShiftModifier if shift else NOMOD
        return ord(ch.upper()), mods
    return 0, NOMOD


def type_text(w: MainWindow, text: str) -> None:
    """Type ``text`` into the focused editor with real press/release key events."""
    for ch in text:
        key, mods = key_event_args(ch)
        QApplication.sendEvent(w.view, QKeyEvent(QEvent.Type.KeyPress, key, mods, ch))
        QApplication.sendEvent(w.view, QKeyEvent(QEvent.Type.KeyRelease, key, mods, ch))


def flush(w: MainWindow) -> None:
    svc = w.controller.autosave
    assert svc is not None
    assert svc.flush(5)


def lock_free(path: Path) -> bool:
    lock = QLockFile(str(lock_path_for(path)))
    lock.setStaleLockTime(0)
    if lock.tryLock(0):
        lock.unlock()
        return True
    return False


@pytest.fixture
def data(tmp_path: Path) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    return d


# ------------------------------------------------------------- switching
def test_switch_never_writes_into_wrong_file(
    qtbot: QtBot, data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow pending autosave of A must land in A, never in B after Open B."""
    a, b = tmp_path / "a.gtree", tmp_path / "b.gtree"
    write_tree(a, "A")
    b_bytes = write_tree(b, "B")
    w = win(qtbot, data, read_document(a), a)
    real = persistence.atomic_write
    writes: list[tuple[Path, list[str]]] = []

    def slow(path: Path, payload: bytes) -> None:
        time.sleep(0.15)
        real(path, payload)
        if path.suffix == ".gtree":
            writes.append((path, names_in(path)))

    monkeypatch.setattr(persistence, "atomic_write", slow)
    c = w.controller
    for i in range(3):
        c.push(AddChildCommand(c.document.model.root_id, f"a{i}"))
    assert w.open_document(b)
    assert names_in(a) == ["A", "a0", "a1", "a2"]  # flushed before the switch
    assert b.read_bytes() == b_bytes  # switching does not save
    assert all(p == a for p, _ in writes)
    assert lock_free(a) and not lock_free(b)
    assert c.undo_stack.undo_count == 0 and not c.undo_stack.can_redo()
    c.push(AddChildCommand(c.document.model.root_id, "b1"))
    flush(w)
    assert names_in(b) == ["B", "b1"]
    assert backup_path(b).read_bytes() == b_bytes  # new .bak session for B
    assert names_in(a) == ["A", "a0", "a1", "a2"]


def test_switch_commits_open_edit_into_old_file(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    a, b = tmp_path / "a.gtree", tmp_path / "b.gtree"
    write_tree(a, "A")
    write_tree(b, "B")
    w = win(qtbot, data, read_document(a), a)
    w.edit_node(w.controller.document.model.root_id)
    type_text(w, "A edited")
    assert w.open_document(b)
    assert names_in(a) == ["A edited"]
    assert names_in(b) == ["B"]
    assert w.scene.editing_node_id is None


@pytest.mark.usefixtures("_drop_lock_left_in_read_only_dir")
def test_old_failure_does_not_mark_new_document_failed(
    qtbot: QtBot, data: Path, tmp_path: Path
) -> None:
    """Old doc's save fails, user switches at once: the new doc's indicator must
    not claim *its* save failed."""
    if os.geteuid() == 0:
        pytest.skip("root ignores permissions")
    ro = tmp_path / "ro"
    ro.mkdir()
    a = ro / "a.gtree"
    write_tree(a, "A")
    b = tmp_path / "b.gtree"
    write_tree(b, "B")
    w = win(qtbot, data, read_document(a), a)
    ro.chmod(0o500)
    try:
        w.controller.push(AddChildCommand(w.controller.document.model.root_id, "x"))
        assert w.open_document(b)  # waits for A's retries, then switches
    finally:
        ro.chmod(0o700)
    qtbot.wait(100)  # deliver any queued status events from A's worker
    assert w.save_status.text() != STATUS_FAILED, (
        f"B shows '{w.save_status.text()}' ({w.save_status.toolTip()}) "
        "although nothing was saved to B yet"
    )
    w.controller.push(AddChildCommand(w.controller.document.model.root_id, "y"))
    qtbot.waitUntil(lambda: w.save_status.text() == STATUS_SAVED, timeout=3000)


@pytest.fixture
def _drop_lock_left_in_read_only_dir(tmp_path: Path) -> Iterator[None]:
    """QLockFile cannot delete its file while the folder is read-only (test setup
    artifact, not an app defect): remove it after permissions are restored."""
    yield
    for p in (tmp_path / "ro").glob("*.lock"):
        p.unlink()


def test_open_same_file_is_noop(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    a = tmp_path / "a.gtree"
    write_tree(a, "A")
    w = win(qtbot, data, read_document(a), a)
    c = w.controller
    c.push(AddChildCommand(c.document.model.root_id, "k"))
    svc = c.autosave
    assert w.open_document(tmp_path / "." / "a.gtree")
    assert c.autosave is svc and c.undo_stack.undo_count == 1 and w.holds_lock


# ------------------------------------------------------------- errors
@pytest.mark.parametrize("kind", ["missing", "garbage", "truncated", "unreadable", "directory"])
def test_open_errors_leave_everything_untouched(
    qtbot: QtBot, data: Path, tmp_path: Path, kind: str
) -> None:
    a = tmp_path / "a.gtree"
    write_tree(a, "A")
    w = win(qtbot, data, read_document(a), a)
    c = w.controller
    c.push(AddChildCommand(c.document.model.root_id, "k"))
    bad = tmp_path / f"bad-{kind}.gtree"
    if kind == "garbage":
        bad.write_bytes(b"not a tree at all")
    elif kind == "truncated":
        bad.write_bytes(write_tree(tmp_path / "full.gtree", "F", "g")[:-7])
    elif kind == "unreadable":
        if os.geteuid() == 0:
            pytest.skip("root ignores permissions")
        write_tree(bad, "U")
        bad.chmod(0o000)
    elif kind == "directory":
        bad.mkdir()
    doc, svc, undo = c.document, c.autosave, c.undo_stack.undo_count
    try:
        assert not w.open_document(bad)
    finally:
        if bad.is_file():
            bad.chmod(0o600)
    assert c.document is doc and c.autosave is svc and c.undo_stack.undo_count == undo
    assert w.file_path == a and w.holds_lock and not lock_free(a)
    assert len(dlg(w).errors) == 1
    msg = dlg(w).errors[0]
    assert bad.name in msg and "Traceback" not in msg and len(msg) < 400
    c.push(AddChildCommand(c.document.model.root_id, "after"))
    flush(w)
    assert "after" in names_in(a)


# ------------------------------------------------------------- Save As
def test_untitled_save_as_moves_file_lock_and_autosave(
    qtbot: QtBot, data: Path, tmp_path: Path
) -> None:
    w = win(qtbot, data)
    untitled = data / "untitled.gtree"
    type_text(w, "Root")
    target = tmp_path / "out" / "family"  # no extension, folder missing
    dlg(w).save_answers.append(target)
    undo_before = None
    assert w.save()  # Ctrl+S on untitled -> Save As; commits the edit first
    final = target.with_name("family.gtree")
    assert names_in(final) == ["Root"]
    assert not untitled.exists() and lock_free(untitled) and not lock_free(final)
    assert w.file_path == final and w.controller.document.title == "family"
    undo_before = w.controller.undo_stack.undo_count
    assert undo_before == 1  # history kept, Save As added no entry
    w.controller.push(AddChildCommand(w.controller.document.model.root_id, "kid"))
    flush(w)
    assert names_in(final) == ["Root", "kid"]
    assert not untitled.exists()
    assert final in RecentFiles(data / "recent.json").paths()
    assert untitled not in RecentFiles(data / "recent.json").paths()


def test_save_as_onto_untitled_path_does_not_loop(qtbot: QtBot, data: Path) -> None:
    w = win(qtbot, data)
    untitled = data / "untitled.gtree"
    type_text(w, "x")
    dlg(w).save_answers.extend([untitled] * 5)
    w.save_as(untitled)
    assert dlg(w).save_prompts <= 1, (
        f"Save As onto the current untitled file re-opened the Save As dialog "
        f"{dlg(w).save_prompts} times"
    )


def test_save_as_onto_existing_unrelated_file(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    other = tmp_path / "other.gtree"
    other_bytes = write_tree(other, "Other")
    w = win(qtbot, data)
    type_text(w, "Mine")
    assert w.save_as(other)
    assert names_in(other) == ["Mine"]
    assert backup_path(other).read_bytes() == other_bytes  # overwritten file kept once


def test_save_as_refuses_locked_target(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    target = tmp_path / "t.gtree"
    write_tree(target, "T")
    holder = win(qtbot, tmp_path / "data2", read_document(target), target)
    assert holder.holds_lock
    w = win(qtbot, data)
    type_text(w, "Mine")
    svc = w.controller.autosave
    assert not w.save_as(target)
    assert names_in(target) == ["T"]
    assert w.controller.autosave is svc and w.file_path == data / "untitled.gtree"
    assert w.holds_lock and dlg(w).errors
    holder.close()


def test_save_as_failure_keeps_old_target(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root ignores permissions")
    a = tmp_path / "a.gtree"
    write_tree(a, "A")
    w = win(qtbot, data, read_document(a), a)
    ro = tmp_path / "ro"
    ro.mkdir()
    (ro / "x.gtree.lock").touch()  # lock creation must work; make the dir read-only after
    (ro / "x.gtree.lock").unlink()
    svc = w.controller.autosave

    real = persistence.atomic_write

    def refuse(path: Path, payload: bytes) -> None:
        if path.parent == ro:
            raise PermissionError("read-only folder")
        real(path, payload)

    mp = pytest.MonkeyPatch()
    mp.setattr(persistence, "atomic_write", refuse)
    mp.setattr(persistence.time, "sleep", lambda s: None)
    try:
        assert not w.save_as(ro / "x.gtree")
    finally:
        mp.undo()
    assert w.file_path == a and w.controller.autosave is svc and w.holds_lock
    assert lock_free(ro / "x.gtree")
    assert w.controller.document.title != "x"
    w.controller.push(AddChildCommand(w.controller.document.model.root_id, "still"))
    flush(w)
    assert "still" in names_in(a)


def test_ctrl_s_named_one_write_no_undo_entry(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    a = tmp_path / "a.gtree"
    write_tree(a, "A")
    w = win(qtbot, data, read_document(a), a)
    svc = w.controller.autosave
    assert svc is not None
    before = svc.saves_written
    assert w.save()
    assert svc.saves_written == before + 1
    assert w.controller.undo_stack.undo_count == 0
    assert names_in(a) == ["A"]


# ------------------------------------------------------------- locks
def test_second_instance_read_only_and_never_deletes_untitled(
    qtbot: QtBot, data: Path, tmp_path: Path
) -> None:
    first = win(qtbot, data)
    type_text(first, "first")
    first.scene.commit_edit()
    flush(first)
    second = win(qtbot, data, read_document(data / "untitled.gtree"))
    assert second.controller.document.read_only and second.read_only_reason == READ_ONLY_LOCKED
    assert second.controller.autosave is None and not second.holds_lock
    root = second.controller.document.model.root_id
    assert second.add_child(root) is None
    second.edit_node(root)
    assert second.scene.editing_node_id is None
    copy = tmp_path / "copy.gtree"
    assert second.save_as(copy)
    assert names_in(copy) == ["first"]
    assert (data / "untitled.gtree").exists()  # the other instance's file survives
    assert not second.controller.document.read_only
    second.close()
    first.close()
    assert lock_free(data / "untitled.gtree")


HOLDER = textwrap.dedent(
    """
    import sys, time
    from PySide6.QtCore import QLockFile
    lock = QLockFile(sys.argv[1])
    lock.setStaleLockTime(0)
    assert lock.tryLock(0)
    print("LOCKED", flush=True)
    time.sleep(60)
    """
)


@pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL")
def test_sigkilled_holder_lock_recovered_for_named_file(
    qtbot: QtBot, data: Path, tmp_path: Path
) -> None:
    a = tmp_path / "a.gtree"
    a_bytes = write_tree(a, "A")
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(SRC), os.environ.get("PYTHONPATH", "")]),
    }
    proc = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(lock_path_for(a))],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == b"LOCKED"
        w = win(qtbot, data)
        assert w.open_document(a)
        assert w.controller.document.read_only and dlg(w).warnings
        w.controller.push(AddChildCommand(w.controller.document.model.root_id, "x"))
        assert a.read_bytes() == a_bytes
    finally:
        proc.kill()
        proc.wait(10)
        for s in (proc.stdout, proc.stderr):
            if s:
                s.close()
    assert lock_path_for(a).exists()  # crashed holder left its lock
    w2 = win(qtbot, data / "2")
    assert w2.open_document(a)
    assert not w2.controller.document.read_only and w2.holds_lock
    w2.close()
    assert not lock_path_for(a).exists()


# ------------------------------------------------------------- newer version
def test_newer_version_never_written_and_save_as_refused(
    qtbot: QtBot, data: Path, tmp_path: Path
) -> None:
    newer = tmp_path / "newer.gtree"
    raw = write_tree(newer, "N", "c", version=99)
    w = win(qtbot, data)
    assert w.open_document(newer)
    assert w.read_only_reason == READ_ONLY_NEWER and dlg(w).warnings
    assert not lock_path_for(newer).exists() and not w.holds_lock
    root = w.controller.document.model.root_id
    assert w.add_child(root) is None
    assert not w.save()  # Save -> Save As -> refused
    assert not w.save_as(tmp_path / "copy.gtree")
    assert not (tmp_path / "copy.gtree").exists()
    w.close()
    assert newer.read_bytes() == raw and not backup_path(newer).exists()


# ------------------------------------------------------------- New
def test_new_confirmation_and_bak(qtbot: QtBot, data: Path) -> None:
    w = win(qtbot, data)
    type_text(w, "precious")
    w.scene.commit_edit()
    flush(w)
    dlg(w).confirm_answers.append(False)
    assert not w.new_document()
    assert model_names(w) == ["precious"]
    dlg(w).confirm_answers.append(True)
    assert w.new_document()
    untitled = data / "untitled.gtree"
    assert names_in(untitled) == [""]
    assert names_in(backup_path(untitled)) == ["precious"]
    assert w.scene.editing_node_id == w.controller.document.model.root_id
    assert w.controller.undo_stack.undo_count == 0
    # blank untitled: no question
    assert w.new_document()
    assert len(dlg(w).confirms) == 2


def test_new_from_named_file_does_not_ask(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    a = tmp_path / "a.gtree"
    write_tree(a, "A")
    w = win(qtbot, data, read_document(a), a)
    w.controller.push(AddChildCommand(w.controller.document.model.root_id, "k"))
    assert w.new_document()
    assert dlg(w).confirms == []
    assert names_in(a) == ["A", "k"] and lock_free(a)
    assert w.file_path == data / "untitled.gtree" and w.holds_lock


# ------------------------------------------------------------- recent files
def test_recent_files_order_dedupe_cap_prune_and_bad_store(tmp_path: Path) -> None:
    store = tmp_path / "d" / "recent.json"
    r = RecentFiles(store)
    files = []
    for i in range(12):
        p = tmp_path / f"f{i}.gtree"
        p.write_bytes(b"x")
        files.append(p)
        r.add(p)
    r.add(tmp_path / "x" / ".." / "f3.gtree")  # same file, different spelling
    paths = RecentFiles(store).paths()
    assert len(paths) == 10
    assert paths[0] == files[3]
    assert paths[1:] == [files[i] for i in (11, 10, 9, 8, 7, 6, 5, 4, 2)]
    files[11].unlink()
    assert files[11] not in RecentFiles(store).prune()
    store.write_text("{not json", encoding="utf-8")
    assert RecentFiles(store).paths() == []
    store.write_text('[1, null, "", "rel.gtree"]', encoding="utf-8")
    loaded = RecentFiles(store).paths()
    assert all(p.is_absolute() for p in loaded)


def test_recent_menu_lists_and_opens(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    a = tmp_path / "\u05d0 tree.gtree"
    write_tree(a, "A")
    w = win(qtbot, data)
    assert w.open_document(a)
    w.rebuild_recent_menu()
    entries = [act for act in w.recent_menu.actions() if act.data()]
    assert [Path(act.data()) for act in entries] == [a]
    assert (data / "recent.json").exists()


# ----------------------------------------------- re-verification of M8 fixes
def _failing_writes_for(monkeypatch: pytest.MonkeyPatch, bad: Path) -> None:
    real = persistence.atomic_write

    def refuse(path: Path, payload: bytes) -> None:
        if path == bad:
            raise PermissionError("read-only folder")
        real(path, payload)

    monkeypatch.setattr(persistence, "atomic_write", refuse)
    monkeypatch.setattr(persistence.time, "sleep", lambda s: None)


def test_rapid_switches_after_failure_never_blame_new_docs(
    qtbot: QtBot, data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, c = (tmp_path / f"{n}.gtree" for n in "abc")
    for p in (a, b, c):
        write_tree(p, p.stem.upper())
    w = win(qtbot, data, read_document(a), a)
    _failing_writes_for(monkeypatch, a)
    w.controller.push(AddChildCommand(w.controller.document.model.root_id, "x"))
    assert w.open_document(b)
    assert w.open_document(c)  # no event-loop turn in between: A's events still queued
    qtbot.wait(100)
    assert w.save_status.text() != STATUS_FAILED
    assert w.last_switch_problem is not None and "a.gtree" in w.last_switch_problem
    assert "b.gtree" not in (w.last_switch_problem or "")
    # back to A in a later turn: the new A session starts clean
    assert w.open_document(a)
    qtbot.wait(100)
    assert w.save_status.text() != STATUS_FAILED
    w.controller.push(AddChildCommand(w.controller.document.model.root_id, "x2"))
    qtbot.waitUntil(lambda: w.save_status.text() == STATUS_FAILED, timeout=3000)  # real one
    assert "a.gtree" in w.save_status.toolTip() or "read-only" in w.save_status.toolTip()


def test_failure_then_save_as_ends_saved_at_new_path(
    qtbot: QtBot, data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = tmp_path / "a.gtree"
    write_tree(a, "A")
    w = win(qtbot, data, read_document(a), a)
    _failing_writes_for(monkeypatch, a)
    w.controller.push(AddChildCommand(w.controller.document.model.root_id, "x"))
    qtbot.waitUntil(lambda: w.save_status.text() == STATUS_FAILED, timeout=3000)
    d = tmp_path / "d.gtree"
    assert w.save_as(d)
    qtbot.wait(100)
    assert w.save_status.text() == STATUS_SAVED
    assert names_in(d) == ["A", "x"]
    assert w.file_path == d and lock_free(a) and not lock_free(d)


@pytest.mark.parametrize("spelling", ["symlink", "relative", "dotted"])
def test_save_as_current_named_file_any_spelling_writes_now(
    qtbot: QtBot, data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    named = tmp_path / "n.gtree"
    write_tree(named, "N")
    w = win(qtbot, data, read_document(named), named)
    w.controller.push(AddChildCommand(w.controller.document.model.root_id, "k"))
    if spelling == "symlink":
        target = tmp_path / "link.gtree"
        target.symlink_to(named)
    elif spelling == "relative":
        monkeypatch.chdir(tmp_path)
        target = Path("n.gtree")
    else:
        target = tmp_path / "sub" / ".." / "n.gtree"
        (tmp_path / "sub").mkdir()
    assert w.save_as(target)
    assert dlg(w).errors == [] and dlg(w).save_prompts == 0
    assert names_in(named) == ["N", "k"]
    assert w.file_path == named and w.holds_lock
    if spelling == "symlink":
        assert target.is_symlink()  # not replaced by a regular file


def test_save_as_symlink_to_untitled_refused_once(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    w = win(qtbot, data)
    type_text(w, "u")
    link = tmp_path / "alias.gtree"
    link.symlink_to(data / "untitled.gtree")
    dlg(w).save_answers.extend([link] * 3)
    assert not w.save_as()
    assert dlg(w).save_prompts == 1 and dlg(w).errors
    assert w.is_untitled and w.holds_lock
    flush(w)
    assert names_in(data / "untitled.gtree") == ["u"]
    assert link.is_symlink()


def test_save_as_case_variant_of_current_file_is_safe(
    qtbot: QtBot, data: Path, tmp_path: Path
) -> None:
    """On a case-insensitive file system 'N.GTREE' is the open file: whatever the app
    does, it must not lose data, loop, or leave a second lock behind."""
    named = tmp_path / "n.gtree"
    write_tree(named, "N")
    w = win(qtbot, data, read_document(named), named)
    w.controller.push(AddChildCommand(w.controller.document.model.root_id, "k"))
    dlg(w).save_answers.extend([tmp_path / "N.GTREE"] * 3)
    w.save_as()
    assert dlg(w).save_prompts == 1
    flush(w)
    assert names_in(named) == ["N", "k"]
    assert w.holds_lock
    w.close()
    assert lock_free(named)
