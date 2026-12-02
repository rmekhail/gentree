"""Independent M9 verification tests (tester): undo/redo UI, shortcuts, animation
toggle, viewport-on-leave, same-file detection, and the Space-key fix.

Every file lives under ``tmp_path``. Shortcuts are sent as real key events to the
focused widget of an active window. Nothing touches real user locations.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget
from pytestqt.qtbot import QtBot

from gentree.core.codec import BsonCodec
from gentree.core.commands import AddChildCommand, RenameCommand, UndoStack
from gentree.core.persistence import Preferences, RecentFiles, backup_path, read_document
from gentree.core.schema import TreeDocument, ViewState, dump_document
from gentree.ui.main_window import FileDialogs, MainWindow

NOMOD = Qt.KeyboardModifier.NoModifier
CTRL = Qt.KeyboardModifier.ControlModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier


class Dialogs(FileDialogs):
    def __init__(self) -> None:
        self.open_answers: list[Path | None] = []
        self.save_answers: list[Path | None] = []
        self.confirm_answers: list[bool] = []
        self.calls: list[str] = []
        self.errors: list[str] = []

    def open_path(self, parent: QWidget, start: Path | None) -> Path | None:
        self.calls.append("open")
        return self.open_answers.pop(0) if self.open_answers else None

    def save_path(self, parent: QWidget, suggested: Path | None) -> Path | None:
        self.calls.append("save")
        return self.save_answers.pop(0) if self.save_answers else None

    def error(self, parent: QWidget, title: str, text: str) -> None:
        self.errors.append(text)

    def warning(self, parent: QWidget, title: str, text: str) -> None:
        self.calls.append("warning")

    def confirm(self, parent: QWidget, title: str, text: str) -> bool:
        self.calls.append("confirm")
        return self.confirm_answers.pop(0) if self.confirm_answers else False


@pytest.fixture
def data(tmp_path: Path) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    return d


def win(
    qtbot: QtBot,
    data: Path,
    document: TreeDocument | None = None,
    path: Path | None = None,
    prefs: Preferences | None = None,
) -> MainWindow:
    untitled = data / "untitled.gtree"
    w = MainWindow(
        document,
        autosave_path=path or untitled,
        untitled_path=untitled,
        recent=RecentFiles(data / "recent.json"),
        dialogs=Dialogs(),
        preferences=prefs,
    )
    qtbot.addWidget(w)
    w.resize(900, 600)
    w.show()
    qtbot.waitExposed(w)
    w.activateWindow()
    qtbot.waitUntil(lambda: QApplication.activeWindow() is w, timeout=2000)
    return w


def dlg(w: MainWindow) -> Dialogs:
    assert isinstance(w.dialogs, Dialogs)
    return w.dialogs


def key_event_args(ch: str) -> tuple[int, Qt.KeyboardModifier]:
    if len(ch) == 1 and " " <= ch <= "~":
        shift = ch.isalpha() and ch.isupper()
        return ord(ch.upper()), (SHIFT if shift else NOMOD)
    return 0, NOMOD


def type_text(w: MainWindow, text: str) -> None:
    for ch in text:
        key, mods = key_event_args(ch)
        QApplication.sendEvent(w.view, QKeyEvent(QEvent.Type.KeyPress, key, mods, ch))
        QApplication.sendEvent(w.view, QKeyEvent(QEvent.Type.KeyRelease, key, mods, ch))


def shortcut(qtbot: QtBot, w: MainWindow, key: Qt.Key, mods: Qt.KeyboardModifier = NOMOD) -> None:
    """A real key press on the focused widget (goes through Qt's shortcut map)."""
    target = QApplication.focusWidget() or w.view
    qtbot.keyClick(target, key, mods)


def state(doc: TreeDocument) -> list[tuple[str, str, str | None, list[str]]]:
    return [(n.id, n.name, n.parent_id, list(n.children)) for n in doc.model.nodes()]


def file_matches(w: MainWindow, path: Path) -> None:
    svc = w.controller.autosave
    assert svc is not None and svc.flush(5)
    assert state(read_document(path)) == state(w.controller.document)


def write_tree(path: Path, *names: str, view: ViewState | None = None) -> bytes:
    doc = TreeDocument.new()
    st = UndoStack(doc.model)
    st.push(RenameCommand(doc.model.root_id, names[0]))
    for n in names[1:]:
        st.push(AddChildCommand(doc.model.root_id, n))
    if view is not None:
        doc.view = view
    raw = BsonCodec().encode(dump_document(doc))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return raw


@pytest.fixture(autouse=True)
def _app_data_is_temporary() -> Iterator[None]:
    """In-process guard: the app-data dir of this session is a temp dir."""
    from gentree import app

    assert "gentree-test-data-" in str(app.data_dir())
    yield


# ------------------------------------------------------------ undo / redo UI
def test_edit_menu_texts_enabled_and_file_after_every_step(qtbot: QtBot, data: Path) -> None:
    w = win(qtbot, data)
    path = data / "untitled.gtree"
    menus = [a.text().replace("&", "") for a in w.menuBar().actions()]
    assert "Edit" in menus
    assert not w.undo_action.isEnabled() and not w.redo_action.isEnabled()
    type_text(w, "Ann Lee")
    assert w.undo_action.isEnabled()  # a changed name is being edited
    assert "Rename" in w.undo_action.text()
    shortcut(qtbot, w, Qt.Key.Key_Tab)  # commit + add child
    c = w.controller
    assert c.undo_stack.undo_count == 2
    assert w.undo_action.text().replace("&", "") == "Undo Add Child"
    file_matches(w, path)
    w.scene.commit_edit()
    snapshots = [state(c.document)]
    for _ in range(2):
        shortcut(qtbot, w, Qt.Key.Key_Z, CTRL)
        file_matches(w, path)
        snapshots.append(state(c.document))
    assert not w.undo_action.isEnabled()
    assert w.redo_action.text().replace("&", "") == "Redo Rename"
    assert c.document.model.root.name == ""
    shortcut(qtbot, w, Qt.Key.Key_Z, CTRL | SHIFT)
    file_matches(w, path)
    assert c.document.model.root.name == "Ann Lee"
    shortcut(qtbot, w, Qt.Key.Key_Y, CTRL)
    file_matches(w, path)
    assert state(c.document) == snapshots[0]
    assert not w.redo_action.isEnabled() and w.redo_action.text().replace("&", "") == "Redo"


def test_undo_while_editing_reverts_typing_and_redo_restores(qtbot: QtBot, data: Path) -> None:
    w = win(qtbot, data)
    c = w.controller
    root = c.document.model.root_id
    type_text(w, "Typed")
    shortcut(qtbot, w, Qt.Key.Key_Z, CTRL)
    assert w.scene.editing_node_id is None
    assert c.document.model.node(root).name == ""
    assert c.undo_stack.undo_count == 0 and c.undo_stack.can_redo()
    shortcut(qtbot, w, Qt.Key.Key_Z, CTRL | SHIFT)
    assert c.document.model.node(root).name == "Typed"
    file_matches(w, data / "untitled.gtree")


def test_ctrl_z_editing_with_nothing_to_undo_is_harmless(qtbot: QtBot, data: Path) -> None:
    w = win(qtbot, data)
    c = w.controller
    root = c.document.model.root_id
    runs = c.pipeline_runs
    for _ in range(3):
        shortcut(qtbot, w, Qt.Key.Key_Z, CTRL)
    assert w.scene.editing_node_id == root  # still editing
    assert w.scene.node_item(root) is not None
    assert w.scene.node_item(root).text_item.toPlainText() == ""  # type: ignore[union-attr]
    assert c.document.model.node(root).name == "" and c.pipeline_runs == runs
    # typing then deleting back to the original: the editor's local undo may act,
    # but nothing reaches the model until commit
    type_text(w, "ab")
    shortcut(qtbot, w, Qt.Key.Key_Backspace)
    shortcut(qtbot, w, Qt.Key.Key_Backspace)
    shortcut(qtbot, w, Qt.Key.Key_Z, CTRL)
    assert c.undo_stack.undo_count == 0 or c.document.model.node(root).name in ("", "a", "ab")
    assert len(c.document.model) == 1


def test_ctrl_z_while_editing_new_child_removes_it(qtbot: QtBot, data: Path) -> None:
    w = win(qtbot, data)
    c = w.controller
    w.scene.end_edit()
    root = c.document.model.root_id
    new_id = w.add_child(root)
    assert new_id is not None and w.scene.editing_node_id == new_id
    shortcut(qtbot, w, Qt.Key.Key_Z, CTRL)
    assert new_id not in {n.id for n in c.document.model.nodes()}
    assert w.scene.editing_node_id is None and w.scene.node_item(new_id) is None
    file_matches(w, data / "untitled.gtree")


def test_undo_cap_200_through_ui(qtbot: QtBot, data: Path) -> None:
    w = win(qtbot, data)
    w.set_animations_enabled(False)
    c = w.controller
    w.scene.end_edit()
    root = c.document.model.root_id
    for i in range(205):
        assert c.push(AddChildCommand(root, f"n{i}"))
    assert c.undo_stack.undo_count == 200
    undone = 0
    while w.undo_action.isEnabled():
        w.undo_action.trigger()
        undone += 1
        assert undone <= 200
    assert undone == 200
    assert [c.document.model.node(x).name for x in c.document.model.node(root).children] == [
        f"n{i}" for i in range(5)
    ]
    file_matches(w, data / "untitled.gtree")


def test_read_only_undo_redo_disabled(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    doc = TreeDocument.new()
    st = UndoStack(doc.model)
    st.push(RenameCommand(doc.model.root_id, "x"))
    doc.read_only = True
    w = win(qtbot, data, doc, tmp_path / "ro.gtree")
    assert not w.undo_action.isEnabled() and not w.redo_action.isEnabled()
    shortcut(qtbot, w, Qt.Key.Key_Z, CTRL)
    assert doc.model.root.name == "x"
    assert not (tmp_path / "ro.gtree").exists()


def test_undo_stack_changed_is_qt_free() -> None:
    import ast

    src = Path(__file__).resolve().parents[2] / "src" / "gentree" / "core" / "commands.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(("PySide", "PyQt"))
    doc = TreeDocument.new()
    st = UndoStack(doc.model)
    fired: list[int] = []
    st.changed.connect(lambda s: fired.append(s.undo_count))
    st.push(AddChildCommand(doc.model.root_id, "a"))
    st.undo()
    st.redo()
    st.push(RenameCommand(doc.model.root_id, ""))  # no-op: not fired
    st.clear()
    assert fired == [1, 0, 1, 0]


# ------------------------------------------------------------ animation toggle
def test_animation_toggle_persisted_and_applied(qtbot: QtBot, data: Path) -> None:
    store = data / "preferences.json"
    store.write_text(json.dumps({"future": 1}), encoding="utf-8")
    w = win(qtbot, data, prefs=Preferences(store))
    assert w.animate_action.isChecked() and w.scene.animations_enabled
    w.animate_action.trigger()
    assert not w.scene.animations_enabled
    saved = json.loads(store.read_text(encoding="utf-8"))
    assert saved == {"animations": False, "future": 1}
    w.scene.end_edit()
    c = w.controller
    root = c.document.model.root_id
    a = AddChildCommand(root, "a")
    c.push(a)
    c.push(AddChildCommand(a.node_id, "a1"))
    w.add_child(a.node_id)
    assert not w.scene.is_animating()
    w2 = win(qtbot, data / "2", prefs=Preferences(store))
    assert not w2.animate_action.isChecked() and not w2.scene.animations_enabled


def test_default_preferences_write_nothing(qtbot: QtBot, data: Path) -> None:
    w = win(qtbot, data)
    w.animate_action.trigger()
    w.animate_action.trigger()
    assert not (data / "preferences.json").exists()


# ------------------------------------------------------------ viewport on leave
def test_untouched_open_file_not_rewritten_on_close(
    qtbot: QtBot, data: Path, tmp_path: Path
) -> None:
    path = tmp_path / "plain.gtree"
    raw = write_tree(path, "A", "b", "c")
    w = win(qtbot, data, read_document(path), path)
    w.close()
    assert path.read_bytes() == raw and not backup_path(path).exists()


@pytest.mark.parametrize(
    "view",
    [
        ViewState(zoom=9.0, center_x=0.0, center_y=0.0),  # clamped to 3x on open
        ViewState(zoom=1.0, center_x=1e6, center_y=-1e6),  # unreachable centre
        ViewState(zoom=0.05, center_x=10.0, center_y=10.0),  # clamped to 0.2x
    ],
)
def test_untouched_file_with_unreachable_view_not_rewritten(
    qtbot: QtBot, data: Path, tmp_path: Path, view: ViewState
) -> None:
    """The user did nothing; closing must not rewrite the file just because the
    stored view could not be applied exactly."""
    path = tmp_path / "v.gtree"
    raw = write_tree(path, "A", "b", view=view)
    w = win(qtbot, data, read_document(path), path)
    w.close()
    assert path.read_bytes() == raw, "file rewritten on close although nothing changed"


def test_changed_view_saved_once_on_close_without_history(
    qtbot: QtBot, data: Path, tmp_path: Path
) -> None:
    path = tmp_path / "z.gtree"
    write_tree(path, "A", "b")
    w = win(qtbot, data, read_document(path), path)
    w.view.set_zoom(2.5)
    undo = w.controller.undo_stack.undo_count
    svc = w.controller.autosave
    assert svc is not None
    w.close()
    assert read_document(path).view.zoom == pytest.approx(2.5)
    assert svc.saves_written == 1 and w.controller.undo_stack.undo_count == undo


def test_panned_fresh_untitled_creates_no_file(qtbot: QtBot, data: Path) -> None:
    w = win(qtbot, data)
    w.scene.end_edit()
    w.view.set_zoom(2.0)
    w.view.horizontalScrollBar().setValue(w.view.horizontalScrollBar().value() + 50)
    w.close()
    assert not (data / "untitled.gtree").exists()


def test_view_saved_on_switch(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    a, b = tmp_path / "a.gtree", tmp_path / "b.gtree"
    write_tree(a, "A")
    write_tree(b, "B")
    w = win(qtbot, data, read_document(a), a)
    w.view.set_zoom(0.5)
    assert w.open_document(b)
    assert read_document(a).view.zoom == pytest.approx(0.5)
    w.close()


# ------------------------------------------------------------ same file
@pytest.mark.parametrize("variant", ["case", "symlink"])
def test_open_variant_of_current_file_is_noop(
    qtbot: QtBot, data: Path, tmp_path: Path, variant: str
) -> None:
    path = tmp_path / "fam.gtree"
    write_tree(path, "F")
    w = win(qtbot, data, read_document(path), path)
    c = w.controller
    c.push(AddChildCommand(c.document.model.root_id, "k"))
    if variant == "case":
        other = tmp_path / "FAM.GTREE"
        if not other.exists():
            pytest.skip("case-sensitive file system")
    else:
        other = tmp_path / "alias.gtree"
        other.symlink_to(path)
    svc = c.autosave
    assert w.open_document(other)
    assert c.autosave is svc and not c.document.read_only and w.holds_lock
    assert c.undo_stack.undo_count == 1 and dlg(w).calls == []
    assert w.save_as(other)
    assert dlg(w).errors == []
    w.close()


# ------------------------------------------------------------ Space key fix
def _mouse(w: MainWindow, etype: QEvent.Type, p: QPoint, button: Qt.MouseButton) -> None:
    vp = w.view.viewport()
    buttons = button if etype != QEvent.Type.MouseButtonRelease else Qt.MouseButton.NoButton
    ev = QMouseEvent(etype, QPointF(p), QPointF(vp.mapToGlobal(p)), button, buttons, NOMOD)
    QApplication.sendEvent(vp, ev)


def _key(w: MainWindow, etype: QEvent.Type, key: Qt.Key, text: str = "") -> None:
    QApplication.sendEvent(w.view, QKeyEvent(etype, key, NOMOD, text))


def test_real_space_key_types_spaces_in_names(qtbot: QtBot, data: Path) -> None:
    w = win(qtbot, data)
    root = w.controller.document.model.root_id
    target = QApplication.focusWidget() or w.view
    qtbot.keyClicks(target, "Mary Ann  Lee ")
    shortcut(qtbot, w, Qt.Key.Key_Return)
    assert w.controller.document.model.node(root).name == "Mary Ann  Lee "
    assert not w.view.is_panning()


def test_space_drag_pans_only_when_not_editing_and_never_sticks(qtbot: QtBot, data: Path) -> None:
    w = win(qtbot, data)
    c = w.controller
    root = c.document.model.root_id
    w.scene.end_edit()
    for i in range(20):
        c.push(AddChildCommand(root, f"wide name {i} " * 2))
    v = w.view
    v.set_zoom(2.0)
    h = v.horizontalScrollBar()
    h.setValue((h.minimum() + h.maximum()) // 2)
    p = QPoint(300, 300)
    # not editing: Space + left drag pans
    start = h.value()
    _key(w, QEvent.Type.KeyPress, Qt.Key.Key_Space, " ")
    _mouse(w, QEvent.Type.MouseButtonPress, p, Qt.MouseButton.LeftButton)
    assert v.is_panning()
    _mouse(w, QEvent.Type.MouseMove, p + QPoint(40, 0), Qt.MouseButton.LeftButton)
    _mouse(w, QEvent.Type.MouseButtonRelease, p + QPoint(40, 0), Qt.MouseButton.LeftButton)
    _key(w, QEvent.Type.KeyRelease, Qt.Key.Key_Space, " ")
    assert h.value() != start and not v.is_panning()
    # Space held, then an edit starts (F2 on a selected node), then Space released
    _key(w, QEvent.Type.KeyPress, Qt.Key.Key_Space, " ")
    w.edit_node(root)
    _mouse(w, QEvent.Type.MouseButtonPress, p, Qt.MouseButton.LeftButton)
    assert not v.is_panning(), "left press while editing must not pan"
    _mouse(w, QEvent.Type.MouseButtonRelease, p, Qt.MouseButton.LeftButton)
    _key(w, QEvent.Type.KeyRelease, Qt.Key.Key_Space, " ")
    w.scene.end_edit() if w.scene.editing_node_id else None
    # after release nothing is armed: a plain left press does not pan
    _mouse(w, QEvent.Type.MouseButtonPress, p, Qt.MouseButton.LeftButton)
    assert not v.is_panning()
    _mouse(w, QEvent.Type.MouseButtonRelease, p, Qt.MouseButton.LeftButton)
    assert v.viewport().cursor().shape() == Qt.CursorShape.ArrowCursor
    assert [n.name for n in c.document.model.nodes()][1:] == [
        f"wide name {i} " * 2 for i in range(20)
    ]


# ------------------------------------------------------------ all shortcuts
def test_every_documented_shortcut_works(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    w = win(qtbot, data)
    c = w.controller
    root = c.document.model.root_id
    shortcut(qtbot, w, Qt.Key.Key_Escape)  # cancel the initial edit
    assert w.scene.editing_node_id is None
    shortcut(qtbot, w, Qt.Key.Key_F2)  # root still selected
    assert w.scene.editing_node_id == root
    type_text(w, "R")
    shortcut(qtbot, w, Qt.Key.Key_Return)
    assert c.document.model.root.name == "R"
    shortcut(qtbot, w, Qt.Key.Key_Return)  # Enter starts editing
    assert w.scene.editing_node_id == root
    shortcut(qtbot, w, Qt.Key.Key_Escape)
    shortcut(qtbot, w, Qt.Key.Key_Tab)
    assert len(c.document.model) == 2
    shortcut(qtbot, w, Qt.Key.Key_Escape)  # cancel edit of the child
    shortcut(qtbot, w, Qt.Key.Key_Escape)  # clear selection
    assert w.scene.selected_node_id() is None
    shortcut(qtbot, w, Qt.Key.Key_Z, CTRL)
    assert len(c.document.model) == 1
    shortcut(qtbot, w, Qt.Key.Key_Y, CTRL)
    assert len(c.document.model) == 2
    w.view.set_zoom(3.0)
    shortcut(qtbot, w, Qt.Key.Key_0, CTRL)
    assert w.view.zoom() <= 1.0
    w.close()


@pytest.mark.parametrize("how", ["shortcut", "menu"])
def test_open_action_shows_dialog(qtbot: QtBot, data: Path, tmp_path: Path, how: str) -> None:
    """File > Open / Ctrl+O must show the Open dialog and open the chosen file."""
    target = tmp_path / "t.gtree"
    write_tree(target, "T")
    w = win(qtbot, data)
    w.scene.end_edit()
    dlg(w).open_answers.append(target)
    if how == "shortcut":
        shortcut(qtbot, w, Qt.Key.Key_O, CTRL)
    else:
        w.open_action.trigger()
    assert dlg(w).calls == ["open"]
    assert w.file_path == target
    w.close()


@pytest.mark.parametrize("how", ["shortcut", "menu"])
def test_save_as_action_shows_dialog(qtbot: QtBot, data: Path, tmp_path: Path, how: str) -> None:
    """File > Save As / Ctrl+Shift+S must show the Save As dialog and save there."""
    target = tmp_path / "s.gtree"
    w = win(qtbot, data)
    type_text(w, "S")
    dlg(w).save_answers.append(target)
    if how == "shortcut":
        shortcut(qtbot, w, Qt.Key.Key_S, CTRL | SHIFT)
    else:
        w.save_as_action.trigger()
    assert dlg(w).calls == ["save"]
    assert w.file_path == target and read_document(target).model.root.name == "S"
    w.close()


def test_save_and_new_shortcuts(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    w = win(qtbot, data)
    c = w.controller
    type_text(w, "R")
    target = tmp_path / "saved.gtree"
    dlg(w).save_answers.append(target)
    shortcut(qtbot, w, Qt.Key.Key_S, CTRL)  # untitled: Save -> Save As dialog
    assert target.exists() and w.file_path == target
    c.push(AddChildCommand(c.document.model.root_id, "k"))
    shortcut(qtbot, w, Qt.Key.Key_S, CTRL)  # named: writes now, no dialog
    assert dlg(w).calls.count("save") == 1
    assert len(read_document(target).model) == 2
    shortcut(qtbot, w, Qt.Key.Key_N, CTRL)  # from a named file: no question
    assert len(c.document.model) == 1 and w.file_path == data / "untitled.gtree"
    assert "confirm" not in dlg(w).calls
    w.close()


# ------------------------------------------ re-verification of the M9 fixes
def _opened(qtbot: QtBot, data: Path, tmp_path: Path, n: int = 12) -> tuple[MainWindow, Path]:
    path = tmp_path / "tree.gtree"
    write_tree(path, "Root", *[f"child number {i}" for i in range(n)])
    w = win(qtbot, data, read_document(path), path)
    return w, path


def _close_and_check(w: MainWindow, path: Path, raw: bytes, expect_write: bool) -> None:
    w.close()
    assert (path.read_bytes() != raw) is expect_write


def test_zoom_then_back_is_not_a_change(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    """'Only when changed': a user zoom that ends at exactly the view the file was
    shown with writes nothing. (set_zoom round trips drift the centre by ~2 scene
    units at 1x->2x->1x, so the centre is put back explicitly here.)"""
    w, path = _opened(qtbot, data, tmp_path)
    raw = path.read_bytes()
    start = w.view.view_state()
    w.view.set_zoom(2.0)
    w.view.set_zoom(start.zoom)
    w.view.centerOn(start.center_x, start.center_y)
    # QGraphicsView.centerOn lands within 1 scene unit (the documented tolerance)
    assert w.view.view_state().center_x == pytest.approx(start.center_x, abs=1.0)
    _close_and_check(w, path, raw, expect_write=False)


@pytest.mark.parametrize("key", [Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_PageDown])
def test_keyboard_scrolling_counts_as_user_change(
    qtbot: QtBot, data: Path, tmp_path: Path, key: Qt.Key
) -> None:
    w, path = _opened(qtbot, data, tmp_path, n=40)
    w.view.set_zoom(3.0)
    w.view.centerOn(0, 0)
    w.close_view_probe = w.view.view_state()  # type: ignore[attr-defined]
    raw_before = path.read_bytes()
    w.view.setFocus()
    before = w.view.view_state()
    for _ in range(5):
        qtbot.keyClick(w.view, key)
    after = w.view.view_state()
    moved = abs(after.center_x - before.center_x) + abs(after.center_y - before.center_y) > 1
    assert moved, "precondition: the key scrolled the view"
    w.close()
    saved = read_document(path).view
    assert path.read_bytes() != raw_before
    assert saved.center_x == pytest.approx(after.center_x, abs=1.5)
    assert saved.center_y == pytest.approx(after.center_y, abs=1.5)


def test_plain_wheel_scroll_counts_as_user_change(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    from PySide6.QtGui import QWheelEvent

    w, path = _opened(qtbot, data, tmp_path, n=40)
    raw = path.read_bytes()
    w.view.set_zoom(3.0)
    vp = w.view.viewport()
    pos = QPointF(vp.rect().center())
    before = w.view.view_state()
    for _ in range(3):
        ev = QWheelEvent(
            pos,
            QPointF(vp.mapToGlobal(pos.toPoint())),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            NOMOD,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(vp, ev)
    after = w.view.view_state()
    assert after.zoom == pytest.approx(3.0)  # plain wheel scrolls, never zooms
    assert abs(after.center_y - before.center_y) > 1, "precondition: wheel scrolled"
    w.close()
    assert path.read_bytes() != raw
    assert read_document(path).view.center_y == pytest.approx(after.center_y, abs=1.5)


def test_fit_without_change_writes_nothing(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    path = tmp_path / "fit.gtree"
    write_tree(path, "A", "b")
    first = win(qtbot, data, read_document(path), path)
    first.view.fit_all()
    first.close()  # stores the fitted view
    raw = path.read_bytes()
    w = win(qtbot, data / "2", read_document(path), path)
    w.view.fit_all()  # same fit again
    _close_and_check(w, path, raw, expect_write=False)


def test_auto_scroll_after_add_child_needs_no_extra_write(
    qtbot: QtBot, data: Path, tmp_path: Path
) -> None:
    w, path = _opened(qtbot, data, tmp_path, n=30)
    w.view.set_zoom(3.0)
    w.view.centerOn(0, 0)
    w.scene.end_edit()
    svc = w.controller.autosave
    assert svc is not None
    leaf = w.controller.document.model.root.children[-1]
    new_id = w.add_child(leaf)
    assert new_id is not None
    w.scene.commit_edit()
    assert svc.flush(5)
    writes = svc.saves_written
    w.close()
    # one optional view write on close (the user zoomed), never more
    assert svc.saves_written - writes <= 1
    back = read_document(path)
    assert new_id in {n.id for n in back.model.nodes()}
    assert back.view.zoom == pytest.approx(3.0)


def test_switch_after_pan_saves_old_view(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    w, path = _opened(qtbot, data, tmp_path, n=40)
    other = tmp_path / "other.gtree"
    other_raw = write_tree(other, "O")
    w.view.set_zoom(3.0)
    h = w.view.horizontalScrollBar()
    h.triggerAction(h.SliderAction.SliderPageStepAdd)  # a user scroll-bar action
    panned = w.view.view_state()
    assert w.open_document(other)
    saved = read_document(path).view
    assert saved.center_x == pytest.approx(panned.center_x, abs=1.5)
    assert other.read_bytes() == other_raw
    w.close()
    assert other.read_bytes() == other_raw  # untouched second file not rewritten


def test_untouched_file_never_rewritten_after_resize(
    qtbot: QtBot, data: Path, tmp_path: Path
) -> None:
    w, path = _opened(qtbot, data, tmp_path)
    raw = path.read_bytes()
    w.resize(500, 400)
    qtbot.wait(20)
    w.resize(1300, 900)
    qtbot.wait(20)
    _close_and_check(w, path, raw, expect_write=False)


def test_genuine_middle_drag_pan_saved_on_close(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    w, path = _opened(qtbot, data, tmp_path, n=40)
    w.scene.end_edit()
    w.view.set_zoom(3.0)
    w.view.centerOn(0, 0)
    w.close_probe = None  # type: ignore[attr-defined]
    raw = path.read_bytes()
    w.view.set_zoom(3.0)  # baseline-independent: re-zoom to the same value
    p = QPoint(300, 300)
    _mouse(w, QEvent.Type.MouseButtonPress, p, Qt.MouseButton.MiddleButton)
    _mouse(w, QEvent.Type.MouseMove, p + QPoint(-120, -60), Qt.MouseButton.MiddleButton)
    _mouse(w, QEvent.Type.MouseButtonRelease, p + QPoint(-120, -60), Qt.MouseButton.MiddleButton)
    after = w.view.view_state()
    w.close()
    assert path.read_bytes() != raw
    saved = read_document(path).view
    assert saved.center_x == pytest.approx(after.center_x, abs=1.5)
    assert saved.zoom == pytest.approx(3.0)


def test_every_action_in_every_menu_raises_nothing(
    qtbot: QtBot, data: Path, tmp_path: Path
) -> None:
    """Trigger every QAction reachable from the menu bar (dialogs answer 'cancel');
    pytest-qt fails the test on any exception raised inside the Qt event loop."""
    from PySide6.QtGui import QAction

    recent_file = tmp_path / "r.gtree"
    write_tree(recent_file, "R")
    w = win(qtbot, data)
    w.recent.add(recent_file)
    w.rebuild_recent_menu()
    type_text(w, "x")
    seen: list[str] = []
    with qtbot.captureExceptions() as exceptions:
        for top in w.menuBar().actions():
            menu = top.menu()
            assert menu is not None
            menu.aboutToShow.emit()
            stack = list(menu.actions())
            while stack:
                act = stack.pop(0)
                sub = act.menu()
                if sub is not None:
                    sub.aboutToShow.emit()
                    stack.extend(sub.actions())
                    continue
                if act.isSeparator() or not act.isEnabled() or not isinstance(act, QAction):
                    continue
                seen.append(act.text().replace("&", ""))
                act.trigger()
                QApplication.processEvents()
    assert exceptions == [], exceptions
    assert {"New", "Save", "Fit to Window", "Animate Changes"} <= set(seen)
    # Edit > Undo/Redo were reached but disabled after the recent file was opened
    # (fresh history); they are exercised through real shortcuts above.
    assert any(s.startswith("Open") for s in seen)
    w.close()
