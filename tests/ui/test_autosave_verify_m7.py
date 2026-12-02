"""Independent M7 verification tests (tester): autosave through the UI pipeline.

Every autosave path is under ``tmp_path``.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QObject, QPoint, Qt, Slot
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from gentree.core.commands import AddChildCommand, RenameCommand
from gentree.core.persistence import backup_path, read_document
from gentree.core.schema import TreeDocument
from gentree.ui.main_window import STATUS_FAILED, STATUS_SAVED, MainWindow

NOMOD = Qt.KeyboardModifier.NoModifier


def state(doc: TreeDocument) -> list[tuple[str, str, str | None, list[str]]]:
    return [(n.id, n.name, n.parent_id, list(n.children)) for n in doc.model.nodes()]


def make(qtbot: QtBot, path: Path, doc: TreeDocument | None = None) -> MainWindow:
    w = MainWindow(doc, autosave_path=path)
    qtbot.addWidget(w)
    w.resize(900, 600)
    w.show()
    qtbot.waitExposed(w)
    w.activateWindow()
    return w


def flush(w: MainWindow) -> None:
    svc = w.controller.autosave
    assert svc is not None
    assert svc.flush(5)


def file_matches_model(w: MainWindow, path: Path) -> None:
    flush(w)
    back = read_document(path)
    back.model.check_invariants()
    assert state(back) == state(w.controller.document)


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


def press(w: MainWindow, key: Qt.Key) -> None:
    QApplication.sendEvent(w.view, QKeyEvent(QEvent.Type.KeyPress, key, NOMOD))


def test_new_window_does_not_save_until_first_action(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "a" / "untitled.gtree"
    w = make(qtbot, path)
    qtbot.wait(100)
    assert not path.exists()
    # pan/zoom alone never saves
    w.view.set_zoom(2.0)
    w.view.fit_all()
    qtbot.wait(100)
    assert not path.exists()
    assert w.controller.autosave is not None and w.controller.autosave.saves_written == 0
    w.finish()


def test_every_action_yields_valid_file_equal_to_model(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "every.gtree"
    w = make(qtbot, path)
    c = w.controller
    root = c.document.model.root_id
    type_text(w, "Root \u05d0")
    press(w, Qt.Key.Key_Return)  # rename via editor
    file_matches_model(w, path)
    kid = w.add_child(root)  # UI add (enters edit)
    assert kid is not None
    file_matches_model(w, path)
    type_text(w, "Kid e\u0301")
    press(w, Qt.Key.Key_Tab)  # commit + add grandchild
    file_matches_model(w, path)
    assert read_document(path).model.node(kid).name == "Kid e\u0301"
    w.scene.commit_edit()
    n_actions = c.undo_stack.undo_count
    for _ in range(n_actions):
        assert c.undo_stack.undo()
        file_matches_model(w, path)
    for _ in range(n_actions):
        assert c.undo_stack.redo()
        file_matches_model(w, path)
    w.finish()


def test_saved_view_reflects_view_at_last_action(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "view.gtree"
    w = make(qtbot, path)
    w.scene.end_edit()
    w.view.set_zoom(1.7)
    assert w.controller.push(RenameCommand(w.controller.document.model.root_id, "x"))
    flush(w)
    assert read_document(path).view.zoom == pytest.approx(1.7)
    w.finish()


def test_snapshot_taken_on_ui_thread(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "thread.gtree"
    w = make(qtbot, path)
    svc = w.controller.autosave
    assert svc is not None
    seen: list[int] = []
    real = svc.request_save

    def spy(snap: object) -> None:
        seen.append(threading.get_ident())
        real(snap)  # type: ignore[arg-type]

    svc.request_save = spy  # type: ignore[method-assign]
    w.scene.end_edit()
    w.controller.push(AddChildCommand(w.controller.document.model.root_id, "a"))
    assert seen == [threading.main_thread().ident]
    w.finish()


def test_close_commits_edit_and_flushes(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "close.gtree"
    w = make(qtbot, path)
    root = w.controller.document.model.root_id
    type_text(w, "Typed then closed \u0645")
    w.close()  # no explicit flush: close must do it
    assert read_document(path).model.node(root).name == "Typed then closed \u0645"
    assert w.finish() is True  # idempotent


def test_status_bar_saved_then_sticky_failure(qtbot: QtBot, tmp_path: Path) -> None:
    if sys.platform == "win32" or os.geteuid() == 0:
        pytest.skip("needs POSIX permissions")
    folder = tmp_path / "ro"
    folder.mkdir()
    path = folder / "s.gtree"
    w = make(qtbot, path)
    c = w.controller
    w.scene.end_edit()
    c.push(AddChildCommand(c.document.model.root_id, "a"))
    qtbot.waitUntil(lambda: w.save_status.text() == STATUS_SAVED, timeout=3000)
    assert str(path) in w.save_status.toolTip()
    folder.chmod(0o500)
    try:
        c.push(AddChildCommand(c.document.model.root_id, "b"))
        qtbot.waitUntil(lambda: w.save_status.text() == STATUS_FAILED, timeout=5000)
        assert w.save_status.toolTip()
        # another attempt while still failing: the failure stays visible
        c.push(AddChildCommand(c.document.model.root_id, "c"))
        qtbot.wait(100)
        assert w.save_status.text() == STATUS_FAILED
        qtbot.waitUntil(lambda: c.autosave is not None and c.autosave.is_idle(), timeout=5000)
        assert w.save_status.text() == STATUS_FAILED
    finally:
        folder.chmod(0o700)
    c.push(AddChildCommand(c.document.model.root_id, "d"))
    qtbot.waitUntil(lambda: w.save_status.text() == STATUS_SAVED, timeout=5000)
    file_matches_model(w, path)
    w.finish()


def test_encode_failure_reported_and_next_save_works(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "enc.gtree"
    w = make(qtbot, path)
    c = w.controller
    root = c.document.model.root_id
    w.scene.end_edit()
    c.push(RenameCommand(root, "good"))
    flush(w)
    c.push(RenameCommand(root, "bad\ud800"))  # programmatic only; the UI refuses this
    qtbot.waitUntil(lambda: w.save_status.text() == STATUS_FAILED, timeout=3000)
    assert read_document(path).model.root.name == "good"  # last good file kept
    c.push(RenameCommand(root, "fixed"))
    qtbot.waitUntil(lambda: w.save_status.text() == STATUS_SAVED, timeout=3000)
    assert read_document(path).model.root.name == "fixed"
    w.finish()


def test_read_only_document_never_saves(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "ro.gtree"
    doc = TreeDocument.new()
    doc.read_only = True
    w = make(qtbot, path, doc)
    assert w.controller.autosave is None
    w.add_child(doc.model.root_id)
    w.close()
    assert not path.exists()


def test_opening_existing_doc_does_not_rewrite_it(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "open.gtree"
    w0 = make(qtbot, path)
    w0.scene.end_edit()
    w0.controller.push(RenameCommand(w0.controller.document.model.root_id, "v1"))
    w0.close()
    original = path.read_bytes()
    mtime = path.stat().st_mtime_ns
    w = make(qtbot, path, read_document(path))
    qtbot.mouseMove(w.view.viewport(), QPoint(10, 10))
    qtbot.wait(100)
    w.close()
    assert path.read_bytes() == original and path.stat().st_mtime_ns == mtime
    assert not backup_path(path).exists()


def test_backup_rotated_once_per_window_session(qtbot: QtBot, tmp_path: Path) -> None:
    path = tmp_path / "bak.gtree"
    w0 = make(qtbot, path)
    w0.scene.end_edit()
    w0.controller.push(RenameCommand(w0.controller.document.model.root_id, "session1"))
    w0.close()
    s1 = path.read_bytes()
    w = make(qtbot, path, read_document(path))
    c = w.controller
    for i in range(4):
        c.push(AddChildCommand(c.document.model.root_id, f"s2-{i}"))
        flush(w)
    assert backup_path(path).read_bytes() == s1
    w.close()
    assert read_document(backup_path(path)).model.root.name == "session1"
    assert len(read_document(path).model) == 5


def test_no_qt_object_touched_from_worker(qtbot: QtBot, tmp_path: Path) -> None:
    """Status updates must arrive on the UI thread (queued), never call widgets directly."""
    path = tmp_path / "q.gtree"
    w = make(qtbot, path)
    threads: list[int] = []
    real = w._on_save_event

    class Receiver(QObject):
        @Slot(object)
        def on(self, ev: object) -> None:
            threads.append(threading.get_ident())
            real(ev)  # type: ignore[arg-type]

    receiver = Receiver(w)  # lives in the UI thread, like MainWindow
    w._status_bridge.received.disconnect(w._on_save_event)
    w._status_bridge.received.connect(receiver.on)
    w.scene.end_edit()
    w.controller.push(AddChildCommand(w.controller.document.model.root_id, "a"))
    qtbot.waitUntil(lambda: len(threads) >= 2, timeout=3000)
    assert set(threads) == {threading.main_thread().ident}
    w.finish()


# ------------------------------------------------- data-dir override (M7 fix)
_PROBE = (
    "import os\n"
    "from PySide6.QtCore import QStandardPaths\n"
    "from PySide6.QtWidgets import QApplication\n"
    "app = QApplication([]); app.setApplicationName('Gentree')\n"
    "from gentree.app import untitled_path\n"
    "base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)\n"
    "print(base); print(untitled_path())\n"
)


@pytest.mark.parametrize("value", [None, ""])
def test_unset_or_empty_override_keeps_normal_location(value: str | None) -> None:
    """Without GENTREE_DATA_DIR the app uses Qt's AppDataLocation (path only; the
    probe never opens the file)."""
    import subprocess

    env = {k: v for k, v in os.environ.items() if k != "GENTREE_DATA_DIR"}
    env["QT_QPA_PLATFORM"] = "offscreen"
    if value is not None:
        env["GENTREE_DATA_DIR"] = value
    out = subprocess.run(
        [sys.executable, "-c", _PROBE], env=env, capture_output=True, timeout=60, check=True
    )
    base, untitled = out.stdout.decode().splitlines()[-2:]
    assert Path(untitled) == Path(base) / "untitled.gtree"
    assert "gentree-test-data-" not in untitled


def test_session_data_dir_is_temporary_and_main_uses_it() -> None:
    import tempfile

    from gentree import app

    data = Path(os.environ["GENTREE_DATA_DIR"])
    assert data.is_relative_to(Path(tempfile.gettempdir()).resolve()) or data.is_relative_to(
        Path(tempfile.gettempdir())
    )
    assert app.untitled_path().parent == data
    assert not app.untitled_path().is_relative_to(Path.home() / "Library" / "Application Support")
