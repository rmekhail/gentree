"""Independent M6 verification tests (tester): in-place edit, offscreen.

Keys go to the view (as a user's keystrokes would); clicks are real mouse events
on the viewport. Non-ASCII text is typed with QKeyEvents carrying text.
"""

from __future__ import annotations

import itertools

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget
from pytestqt.qtbot import QtBot

from gentree.controller import Controller
from gentree.core.codec import decode_document, encode_document
from gentree.core.commands import AddChildCommand, RenameCommand
from gentree.core.layout import compute
from gentree.core.schema import TreeDocument
from gentree.ui.main_window import MainWindow
from gentree.ui.node_item import NodeItem, OverlayButton

TOL = 1e-6
NOMOD = Qt.KeyboardModifier.NoModifier


# ----------------------------------------------------------------- helpers
def show(qtbot: QtBot, w: MainWindow) -> MainWindow:
    qtbot.addWidget(w)
    w.resize(900, 600)
    w.show()
    qtbot.waitExposed(w)
    w.activateWindow()
    return w


@pytest.fixture
def window(qtbot: QtBot) -> MainWindow:
    return show(qtbot, MainWindow())


def item_of(w: MainWindow, nid: str) -> NodeItem:
    it = w.scene.node_item(nid)
    assert it is not None
    return it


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


def press(w: MainWindow, key: Qt.Key, mods: Qt.KeyboardModifier = NOMOD) -> None:
    QApplication.sendEvent(w.view, QKeyEvent(QEvent.Type.KeyPress, key, mods))
    QApplication.sendEvent(w.view, QKeyEvent(QEvent.Type.KeyRelease, key, mods))


def box_vp(w: MainWindow, it: NodeItem) -> QRectF:
    return w.view.mapFromScene(it.box_rect().translated(it.pos())).boundingRect().toRectF()


def btn_vp(w: MainWindow, b: OverlayButton) -> QRectF:
    return b.deviceTransform(w.view.viewportTransform()).mapRect(b.button_rect())


def click_vp(w: MainWindow, qtbot: QtBot, p: QPoint) -> None:
    qtbot.mouseMove(w.view.viewport(), p)
    qtbot.mouseClick(w.view.viewport(), Qt.MouseButton.LeftButton, pos=p)


def hover(w: MainWindow, qtbot: QtBot, nid: str) -> NodeItem:
    it = item_of(w, nid)
    qtbot.mouseMove(w.view.viewport(), QPoint(1, 1))
    qtbot.mouseMove(w.view.viewport(), box_vp(w, it).center().toPoint())
    assert it.overlay_visible()
    return it


def empty_point(w: MainWindow) -> QPoint:
    """A viewport point not over any box or button."""
    vp = w.view.viewport().rect()
    for x, y in itertools.product(range(5, vp.width(), 40), range(5, vp.height(), 40)):
        p = QPoint(x, y)
        if not w.view.items(p):
            return p
    raise AssertionError("no empty point")


def assert_layout_ok(c: Controller) -> None:
    scene = c.scene
    sizes = {nid: it.box_size() for nid, it in scene.node_items().items()}
    expected = compute(c.document.model, sizes, c.config)
    for nid, (x, y) in expected.items():
        it = scene.node_item(nid)
        assert it is not None
        assert (it.pos().x(), it.pos().y()) == pytest.approx((x, y), abs=TOL)
    boxes = [it.box_rect().translated(it.pos()) for it in scene.node_items().values()]
    for a, b in itertools.combinations(boxes, 2):
        inter = a.intersected(b)
        assert inter.width() <= TOL or inter.height() <= TOL


def three_siblings(w: MainWindow) -> tuple[Controller, str, list[str]]:
    c = w.controller
    root = c.document.model.root_id
    w.scene.end_edit()  # cancel the initial root edit
    ids = []
    for n in ("a", "b", "c"):
        cmd = AddChildCommand(root, n)
        assert c.push(cmd)
        ids.append(cmd.node_id)
    return c, root, ids


# -------------------------------------------------------------- start of edit
def test_new_window_root_edit_receives_typing_immediately(window: MainWindow) -> None:
    root = window.controller.document.model.root_id
    assert window.scene.editing_node_id == root
    assert window.scene.focusItem() is item_of(window, root).text_item
    type_text(window, "Root \u0645")
    press(window, Qt.Key.Key_Return)
    assert window.controller.document.model.node(root).name == "Root \u0645"
    assert window.controller.undo_stack.undo_count == 1


def test_loaded_document_not_editing_and_f2_starts(qtbot: QtBot) -> None:
    doc = TreeDocument.new()
    doc.model.node(doc.model.root_id)  # sanity
    w = show(qtbot, MainWindow(doc))
    root = doc.model.root_id
    assert w.scene.editing_node_id is None
    w.view.setFocus()
    press(w, Qt.Key.Key_F2)
    assert w.scene.editing_node_id is None  # nothing selected
    w.scene.select_node(root)
    press(w, Qt.Key.Key_F2, Qt.KeyboardModifier.ControlModifier)
    assert w.scene.editing_node_id is None
    press(w, Qt.Key.Key_F2)
    assert w.scene.editing_node_id == root


@pytest.mark.parametrize(
    ("key", "mods"),
    [
        (Qt.Key.Key_F2, NOMOD),
        (Qt.Key.Key_Return, NOMOD),
        (Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier),
    ],
)
def test_keys_start_edit_and_select_all(
    window: MainWindow, key: Qt.Key, mods: Qt.KeyboardModifier
) -> None:
    c, _root, ids = three_siblings(window)
    window.scene.select_node(ids[1])
    window.view.setFocus()
    press(window, key, mods)
    assert window.scene.editing_node_id == ids[1]
    # all text selected: typing replaces the name
    type_text(window, "Z")
    press(window, Qt.Key.Key_Return)
    assert c.document.model.node(ids[1]).name == "Z"


def test_enter_that_commits_does_not_restart_editing(window: MainWindow) -> None:
    root = window.controller.document.model.root_id
    type_text(window, "x")
    press(window, Qt.Key.Key_Return)
    assert window.scene.editing_node_id is None
    assert window.scene.selected_node_id() == root
    press(window, Qt.Key.Key_Return)  # a second Enter now starts a new edit
    assert window.scene.editing_node_id == root
    assert window.controller.undo_stack.undo_count == 1


# ---------------------------------------------------- Shift+Enter, Esc, no-op
def test_shift_enter_newlines_including_trailing(window: MainWindow) -> None:
    root = window.controller.document.model.root_id
    type_text(window, "a")
    press(window, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    type_text(window, "b")
    press(window, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    press(window, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    assert window.scene.editing_node_id == root
    press(window, Qt.Key.Key_Return)
    assert window.controller.document.model.node(root).name == "a\nb\n\n"


def test_escape_cancels_restores_text_and_size(window: MainWindow) -> None:
    c, _root, ids = three_siblings(window)
    nid = ids[0]
    it = item_of(window, nid)
    size, pos = it.box_size(), it.pos()
    window.edit_node(nid)
    type_text(window, "a much longer name that would wrap " * 3)
    press(window, Qt.Key.Key_Escape)
    assert c.document.model.node(nid).name == "a"
    assert it.text_item.toPlainText() == "a"
    assert it.box_size() == size and it.pos() == pos
    assert not it.is_editing and window.scene.editing_node_id is None
    assert c.undo_stack.undo_count == 3  # only the three setup adds


def test_unchanged_commit_is_noop_even_after_retyping_same_text(window: MainWindow) -> None:
    c, _root, ids = three_siblings(window)
    runs, undo = c.pipeline_runs, c.undo_stack.undo_count
    window.edit_node(ids[2])
    type_text(window, "c")  # replaces the selected "c" by "c"
    press(window, Qt.Key.Key_Return)
    assert c.pipeline_runs == runs and c.undo_stack.undo_count == undo


@pytest.mark.parametrize(
    "name",
    ["a\r\nb", "x\u2028y", "n\u00a0b", "p\u2029q", "  sp  ", "\t", "e\u0301", "tail\n"],
)
def test_unedited_names_never_rewritten(window: MainWindow, name: str) -> None:
    c = window.controller
    root = c.document.model.root_id
    window.scene.end_edit()
    assert c.push(RenameCommand(root, name))
    undo = c.undo_stack.undo_count
    window.edit_node(root)
    press(window, Qt.Key.Key_Return)
    window.edit_node(root)
    window.scene.commit_edit()  # focus-loss path
    assert c.document.model.node(root).name == name
    assert c.undo_stack.undo_count == undo


def test_combining_and_precomposed_stay_distinct(window: MainWindow) -> None:
    c, _root, ids = three_siblings(window)
    window.edit_node(ids[0])
    type_text(window, "e\u0301")
    press(window, Qt.Key.Key_Return)
    window.edit_node(ids[1])
    type_text(window, "\u00e9")
    press(window, Qt.Key.Key_Return)
    m = c.document.model
    assert m.node(ids[0]).name == "e\u0301"
    assert m.node(ids[1]).name == "\u00e9"
    assert m.node(ids[0]).name != m.node(ids[1]).name


@pytest.mark.parametrize(
    "text",
    [
        "\u05d0\u05d1\u05e8\u05d4\u05dd \u05d1\u05df",
        "\u0639\u0628\u062f \u0627\u0644\u0644\u0647",
        "\U0001f469\u200d\U0001f467\u200d\U0001f466 x",
        "\u0915\u094d\u0937",
        "mixed \u05d0 1 \u0645",
        "u\u2028v",
        " lead and trail ",
    ],
)
def test_typed_unicode_round_trips_through_codec(window: MainWindow, text: str) -> None:
    c = window.controller
    root = c.document.model.root_id
    type_text(window, text)
    press(window, Qt.Key.Key_Return)
    assert c.document.model.node(root).name == text
    back = decode_document(encode_document(c.document))
    assert back.model.node(root).name == text
    assert_layout_ok(c)


# -------------------------------------------------------------- focus loss
def test_click_empty_space_commits(window: MainWindow, qtbot: QtBot) -> None:
    root = window.controller.document.model.root_id
    type_text(window, "Ann")
    click_vp(window, qtbot, empty_point(window))
    assert window.controller.document.model.node(root).name == "Ann"
    assert window.scene.editing_node_id is None


def test_click_inside_own_text_does_not_commit(window: MainWindow, qtbot: QtBot) -> None:
    root = window.controller.document.model.root_id
    type_text(window, "Ann")
    text = item_of(window, root).text_item
    p = window.view.mapFromScene(text.sceneBoundingRect().center())
    click_vp(window, qtbot, p)
    assert window.scene.editing_node_id == root
    assert window.controller.document.model.node(root).name == ""


def test_plus_child_on_shifting_sibling_still_adds_once(window: MainWindow, qtbot: QtBot) -> None:
    """Editing 'a' and clicking + Child on 'c': the commit grows 'a' and shifts 'c'
    before the click completes. The click must still add exactly one child to 'c'."""
    c, _root, ids = three_siblings(window)
    a, _b, cc = ids
    window.edit_node(a)
    type_text(window, "W" * 40)  # commit will widen 'a' to the max box width
    it = hover(window, qtbot, cc)
    ov = it.overlay
    assert ov is not None
    old_x = it.pos().x()
    p = btn_vp(window, ov.add_button).center().toPoint()
    qtbot.mouseMove(window.view.viewport(), p)
    qtbot.mouseClick(window.view.viewport(), Qt.MouseButton.LeftButton, pos=p)
    m = c.document.model
    assert m.node(a).name == "W" * 40
    assert it.pos().x() > old_x  # precondition: 'c' moved during the click
    assert len(m.node(cc).children) == 1, "the + Child click was lost or duplicated"
    assert c.undo_stack.undo_count == 5  # 3 adds + rename + add


def test_plus_child_on_growing_edited_node_adds_once(window: MainWindow, qtbot: QtBot) -> None:
    """Editing 'b' with a multi-line name and clicking b's own + Child: the commit
    makes 'b' taller, moving its + Child button down before the release."""
    c, _root, ids = three_siblings(window)
    b = ids[1]
    window.edit_node(b)
    type_text(window, "b")
    for _ in range(3):
        press(window, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        type_text(window, "line")
    it = hover(window, qtbot, b)
    ov = it.overlay
    assert ov is not None
    h0 = it.box_size()[1]
    p = btn_vp(window, ov.add_button).center().toPoint()
    qtbot.mouseMove(window.view.viewport(), p)
    qtbot.mouseClick(window.view.viewport(), Qt.MouseButton.LeftButton, pos=p)
    m = c.document.model
    assert m.node(b).name == "b\nline\nline\nline"
    assert it.box_size()[1] > h0  # precondition: the box grew during the click
    assert len(m.node(b).children) == 1, "the + Child click was lost or duplicated"


def test_edit_button_on_other_node_commits_first(window: MainWindow, qtbot: QtBot) -> None:
    c, _root, ids = three_siblings(window)
    window.edit_node(ids[0])
    type_text(window, "first")
    it = hover(window, qtbot, ids[2])
    ov = it.overlay
    assert ov is not None
    click_vp(window, qtbot, btn_vp(window, ov.edit_button).center().toPoint())
    assert c.document.model.node(ids[0]).name == "first"
    assert window.scene.editing_node_id == ids[2]


def _activate_other_window(qtbot: QtBot) -> QWidget:
    other = QWidget()
    qtbot.addWidget(other)
    other.show()
    other.activateWindow()
    qtbot.wait(50)
    return other


def test_real_window_deactivation_commits_once(window: MainWindow, qtbot: QtBot) -> None:
    """Orchestrator decision (CLAUDE.md literally): any focus loss commits."""
    c = window.controller
    root = c.document.model.root_id
    type_text(window, "Half")
    other = _activate_other_window(qtbot)
    assert c.document.model.node(root).name == "Half"
    assert window.scene.editing_node_id is None
    assert c.undo_stack.undo_count == 1
    # Switching back and forth again commits nothing more.
    window.activateWindow()
    qtbot.wait(50)
    other.activateWindow()
    qtbot.wait(50)
    window.close()
    assert c.undo_stack.undo_count == 1
    assert c.document.model.node(root).name == "Half"


def test_deactivation_with_unchanged_name_is_noop(window: MainWindow, qtbot: QtBot) -> None:
    c = window.controller
    runs = c.pipeline_runs
    _activate_other_window(qtbot)  # the new root edit is left with an unchanged ""
    assert window.scene.editing_node_id is None
    assert c.undo_stack.undo_count == 0 and c.pipeline_runs == runs


def test_deactivation_with_nothing_edited_does_nothing(window: MainWindow, qtbot: QtBot) -> None:
    c, _root, _ids = three_siblings(window)
    runs, undo = c.pipeline_runs, c.undo_stack.undo_count
    _activate_other_window(qtbot)
    window.activateWindow()
    qtbot.wait(50)
    window.close()
    assert c.pipeline_runs == runs and c.undo_stack.undo_count == undo


def test_popup_menu_while_editing_commits_once(window: MainWindow, qtbot: QtBot) -> None:
    c = window.controller
    root = c.document.model.root_id
    type_text(window, "Menu")
    menu = window.menuBar().actions()[0].menu()
    assert menu is not None
    menu.popup(window.mapToGlobal(QPoint(20, 20)))
    qtbot.waitUntil(menu.isVisible, timeout=1000)
    qtbot.wait(20)
    assert c.document.model.node(root).name == "Menu"
    assert c.undo_stack.undo_count == 1
    menu.close()
    qtbot.wait(50)
    window.close()
    assert c.undo_stack.undo_count == 1


def test_close_with_unchanged_edit_is_noop(window: MainWindow) -> None:
    c = window.controller
    runs = c.pipeline_runs
    window.close()
    assert c.undo_stack.undo_count == 0 and c.pipeline_runs == runs


def test_closing_window_while_editing_keeps_typed_name(window: MainWindow, qtbot: QtBot) -> None:
    """Closing the window is the last focus loss; the typed name must not vanish."""
    root = window.controller.document.model.root_id
    type_text(window, "Unsaved")
    window.close()
    qtbot.wait(20)
    assert window.controller.document.model.node(root).name == "Unsaved"


# ---------------------------------------------------- relayout, undo, errors
def test_commit_relayouts_siblings_no_overlap(window: MainWindow) -> None:
    c, _root, ids = three_siblings(window)
    before = item_of(window, ids[2]).pos().x()
    window.edit_node(ids[0])
    type_text(window, "Very long name " * 6)
    press(window, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    type_text(window, "second line")
    press(window, Qt.Key.Key_Return)
    it = item_of(window, ids[0])
    assert c.config.min_box_w < it.box_size()[0] <= c.config.max_box_w
    assert it.box_size()[1] > c.config.min_box_h
    assert item_of(window, ids[2]).pos().x() > before
    assert_layout_ok(c)
    # undo / redo restore name, size and layout
    size = it.box_size()
    assert c.undo_stack.undo()
    assert c.document.model.node(ids[0]).name == "a"
    assert it.box_size()[0] == pytest.approx(c.config.min_box_w)
    assert_layout_ok(c)
    assert c.undo_stack.redo()
    assert it.box_size() == size
    assert_layout_ok(c)


def test_pipeline_run_during_edit_keeps_typed_text(window: MainWindow) -> None:
    c, root, ids = three_siblings(window)
    window.edit_node(ids[0])
    type_text(window, "typing")
    assert c.push(AddChildCommand(root, "late"))  # a redraw while editing
    assert window.scene.editing_node_id == ids[0]
    assert item_of(window, ids[0]).text_item.toPlainText() == "typing"
    press(window, Qt.Key.Key_Return)
    assert c.document.model.node(ids[0]).name == "typing"


def test_unencodable_rename_rejected_with_status(window: MainWindow) -> None:
    c = window.controller
    root = c.document.model.root_id
    window.scene.end_edit()
    undo, runs = c.undo_stack.undo_count, c.pipeline_runs
    assert window.rename_node(root, "bad\ud800name") is False
    assert c.document.model.node(root).name == ""
    assert c.undo_stack.undo_count == undo and c.pipeline_runs == runs
    assert window.statusBar().currentMessage() != ""


def test_read_only_never_edits(qtbot: QtBot) -> None:
    doc = TreeDocument.new()
    doc.read_only = True
    w = show(qtbot, MainWindow(doc))
    root = doc.model.root_id
    w.scene.select_node(root)
    w.view.setFocus()
    for k in (Qt.Key.Key_F2, Qt.Key.Key_Return, Qt.Key.Key_Enter):
        press(w, k)
        assert w.scene.editing_node_id is None
    w.edit_node(root)
    assert w.scene.editing_node_id is None
    assert w.rename_node(root, "x") is False
    assert doc.model.node(root).name == ""


# ------------------------------------------- overlay click latch (defect 1 fix)
def _button(w: MainWindow, qtbot: QtBot, nid: str, which: str) -> tuple[NodeItem, QPoint]:
    w.view.ensure_node_visible(nid)
    it = hover(w, qtbot, nid)
    ov = it.overlay
    assert ov is not None
    b = ov.add_button if which == "add" else ov.edit_button
    p = btn_vp(w, b).center().toPoint()
    assert w.view.viewport().rect().contains(p)
    qtbot.mouseMove(w.view.viewport(), p)
    return it, p


def real_double_click(w: MainWindow, qtbot: QtBot, p: QPoint) -> None:
    """Press, release, double-click, release: the sequence a real double click
    produces (QTest.mouseDClick sends only the double-click event, no release)."""
    vp = w.view.viewport()
    qtbot.mouseClick(vp, Qt.MouseButton.LeftButton, pos=p)
    left = Qt.MouseButton.LeftButton
    for etype, buttons in (
        (QEvent.Type.MouseButtonDblClick, left),
        (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton),
    ):
        local = QPointF(p)
        ev = QMouseEvent(etype, local, QPointF(vp.mapToGlobal(p)), left, buttons, NOMOD)
        QApplication.sendEvent(vp, ev)


def _children(c: Controller) -> dict[str, int]:
    return {n.id: len(n.children) for n in c.document.model.nodes()}


@pytest.mark.parametrize("zoom", [0.2, 1.0, 3.0])
@pytest.mark.parametrize("which", ["add", "edit"])
def test_click_on_shifting_node_acts_once_at_zoom(
    window: MainWindow, qtbot: QtBot, zoom: float, which: str
) -> None:
    c, _root, ids = three_siblings(window)
    a, _b, cc = ids
    window.view.set_zoom(zoom)
    window.view.ensure_node_visible(cc)
    window.edit_node(a)
    type_text(window, "W" * 40)
    it, p = _button(window, qtbot, cc, which)
    old_x = it.pos().x()
    before = _children(c)
    qtbot.mouseClick(window.view.viewport(), Qt.MouseButton.LeftButton, pos=p)
    assert c.document.model.node(a).name == "W" * 40
    assert it.pos().x() > old_x  # the target moved during the click
    after = _children(c)
    if which == "add":
        assert after[cc] == before[cc] + 1
        assert sum(after.values()) == sum(before.values()) + 1
        assert c.undo_stack.undo_count == 5
    else:
        assert after == before
        assert window.scene.editing_node_id == cc
        assert c.undo_stack.undo_count == 4  # 3 adds + the rename only


@pytest.mark.parametrize("which", ["add", "edit"])
def test_drag_off_cancels_and_drag_back_clicks(
    window: MainWindow, qtbot: QtBot, which: str
) -> None:
    c, _root, ids = three_siblings(window)
    vp = window.view.viewport()
    _it, p = _button(window, qtbot, ids[1], which)
    undo = c.undo_stack.undo_count
    qtbot.mousePress(vp, Qt.MouseButton.LeftButton, pos=p)
    far = empty_point(window)
    qtbot.mouseMove(vp, far)
    qtbot.mouseRelease(vp, Qt.MouseButton.LeftButton, pos=far)
    assert c.undo_stack.undo_count == undo
    assert window.scene.editing_node_id is None
    # press, wander off, come back, release: counts once
    _it, p = _button(window, qtbot, ids[1], which)
    qtbot.mousePress(vp, Qt.MouseButton.LeftButton, pos=p)
    qtbot.mouseMove(vp, empty_point(window))
    qtbot.mouseMove(vp, p)
    qtbot.mouseRelease(vp, Qt.MouseButton.LeftButton, pos=p)
    if which == "add":
        assert len(c.document.model.node(ids[1]).children) == 1
        assert c.undo_stack.undo_count == undo + 1
    else:
        assert window.scene.editing_node_id == ids[1]
        assert c.undo_stack.undo_count == undo


def test_release_after_shift_far_from_press_cancels(window: MainWindow, qtbot: QtBot) -> None:
    """The latch must not turn a far-away release into a click."""
    c, _root, ids = three_siblings(window)
    vp = window.view.viewport()
    window.edit_node(ids[0])
    type_text(window, "W" * 40)
    _it, p = _button(window, qtbot, ids[2], "add")
    qtbot.mousePress(vp, Qt.MouseButton.LeftButton, pos=p)  # commits, shifts 'c'
    assert c.document.model.node(ids[0]).name == "W" * 40
    far = QPoint(p.x(), max(2, p.y() - 200))
    qtbot.mouseMove(vp, far)
    qtbot.mouseRelease(vp, Qt.MouseButton.LeftButton, pos=far)
    assert len(c.document.model.node(ids[2]).children) == 0
    assert c.undo_stack.undo_count == 4


def test_two_overlays_visible_only_pressed_node_acts(window: MainWindow, qtbot: QtBot) -> None:
    """Hover 'b' then 'c' (b's overlay lingers 150 ms); a commit-induced relayout
    during the click must not make b's button act."""
    c, _root, ids = three_siblings(window)
    _a, b, cc = ids
    window.edit_node(ids[0])
    type_text(window, "W" * 40)
    ib = hover(window, qtbot, b)
    ic, p = _button(window, qtbot, cc, "add")
    assert ib.overlay_visible() and ic.overlay_visible()
    qtbot.mouseClick(window.view.viewport(), Qt.MouseButton.LeftButton, pos=p)
    m = c.document.model
    assert len(m.node(cc).children) == 1
    assert len(m.node(b).children) == 0
    assert sum(_children(c).values()) == 4


@pytest.mark.parametrize("which", ["add", "edit"])
def test_double_click_button_bounded(window: MainWindow, qtbot: QtBot, which: str) -> None:
    c, root, ids = three_siblings(window)
    _it, p = _button(window, qtbot, ids[1], which)
    before = sum(_children(c).values())
    undo = c.undo_stack.undo_count
    real_double_click(window, qtbot, p)
    qtbot.wait(20)
    m = c.document.model
    m.check_invariants()
    added = sum(_children(c).values()) - before
    if which == "add":
        assert 1 <= added <= 2
        assert len(m.node(ids[1]).children) == added  # all under the clicked node
        assert c.undo_stack.undo_count == undo + added  # no stray renames
    else:
        assert added == 0
        assert c.undo_stack.undo_count == undo
        assert window.scene.editing_node_id == ids[1]
    assert_layout_ok(c)
    assert m.node(root).children == ids


def test_latched_click_after_programmatic_relayout_during_hold(
    window: MainWindow, qtbot: QtBot
) -> None:
    c, root, ids = three_siblings(window)
    vp = window.view.viewport()
    it, p = _button(window, qtbot, ids[2], "add")
    qtbot.mousePress(vp, Qt.MouseButton.LeftButton, pos=p)
    old = QPointF(it.pos())
    assert c.push(AddChildCommand(ids[0], "x"))  # moves things while the button is held
    assert c.push(AddChildCommand(ids[0], "y"))
    assert it.pos() != old
    qtbot.mouseRelease(vp, Qt.MouseButton.LeftButton, pos=p)
    assert len(c.document.model.node(ids[2]).children) == 1
    assert sum(_children(c).values()) == 6
    c.document.model.check_invariants()
    assert root
