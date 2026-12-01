"""Independent M5 verification tests (tester): hover overlay + Add Child, offscreen.

Everything user-facing is driven with real mouse/key events on the viewport.
"""

from __future__ import annotations

import ast
import itertools
import random
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from gentree.controller import Controller
from gentree.core.commands import AddChildCommand, RenameCommand
from gentree.core.layout import compute
from gentree.core.schema import TreeDocument
from gentree.ui.main_window import MainWindow
from gentree.ui.node_item import NodeItem, OverlayButton
from gentree.ui.tree_scene import MOVE_ANIMATION_MS

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "gentree"
TOL = 1.01  # viewport pixel rounding

RTL_AR = "\u0645\u062d\u0645\u062f \u0628\u0646 \u0639\u0628\u062f \u0627\u0644\u0644\u0647"
RTL_HE = "\u05d0\u05d1\u05e8\u05d4\u05dd"
CJK = "\u5f20\u4f1f"
DEVANAGARI = "\u0915\u094d\u0937\u0924\u094d\u0930\u093f\u092f"
ZWJ = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
COMBINING = "e\u0301"


# ----------------------------------------------------------------- helpers
@pytest.fixture
def window(qtbot: QtBot) -> MainWindow:
    w = MainWindow()
    qtbot.addWidget(w)
    w.resize(900, 600)
    w.show()
    qtbot.waitExposed(w)
    w.activateWindow()
    return w


def item_of(w: MainWindow, nid: str) -> NodeItem:
    it = w.scene.node_item(nid)
    assert it is not None
    return it


def box_vp(w: MainWindow, it: NodeItem) -> QRectF:
    return w.view.mapFromScene(it.box_rect().translated(it.pos())).boundingRect().toRectF()


def btn_vp(w: MainWindow, b: OverlayButton) -> QRectF:
    return b.deviceTransform(w.view.viewportTransform()).mapRect(b.button_rect())


def move(w: MainWindow, qtbot: QtBot, p: QPoint) -> None:
    qtbot.mouseMove(w.view.viewport(), p)


def hover_node(w: MainWindow, qtbot: QtBot, nid: str) -> NodeItem:
    it = item_of(w, nid)
    w.view.ensure_node_visible(nid)
    move(w, qtbot, QPoint(1, 1))
    move(w, qtbot, box_vp(w, it).center().toPoint())
    assert it.overlay_visible(), "hovering the box must show its overlay"
    return it


def click_button(w: MainWindow, qtbot: QtBot, nid: str, which: str) -> None:
    it = hover_node(w, qtbot, nid)
    ov = it.overlay
    assert ov is not None
    b = ov.add_button if which == "add" else ov.edit_button
    p = btn_vp(w, b).center().toPoint()
    assert w.view.viewport().rect().contains(p)
    move(w, qtbot, p)
    assert it.overlay_visible()
    qtbot.mouseClick(w.view.viewport(), Qt.MouseButton.LeftButton, pos=p)


def click_add(w: MainWindow, qtbot: QtBot, nid: str) -> str:
    model = w.controller.document.model
    before = {n.id for n in model.nodes()}
    click_button(w, qtbot, nid, "add")
    after = {n.id for n in model.nodes()}
    new = after - before
    assert len(new) == 1, f"expected exactly one new node, got {len(new)}"
    return new.pop()


def key(
    w: MainWindow, k: Qt.Key, mods: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier
) -> None:
    QApplication.sendEvent(w.view, QKeyEvent(QEvent.Type.KeyPress, k, mods))
    QApplication.sendEvent(w.view, QKeyEvent(QEvent.Type.KeyRelease, k, mods))


def assert_geometry_matches_layout(c: Controller) -> None:
    model = c.document.model
    scene = c.scene
    sizes = {nid: it.box_size() for nid, it in scene.node_items().items()}
    expected = compute(model, sizes, c.config)
    assert set(scene.node_items()) == {n.id for n in model.nodes()}
    for nid, (x, y) in expected.items():
        pos = item_of_scene(c, nid).pos()
        assert (pos.x(), pos.y()) == pytest.approx((x, y))
    boxes = [(nid, it.box_rect().translated(it.pos())) for nid, it in scene.node_items().items()]
    for (a, ra), (b, rb) in itertools.combinations(boxes, 2):
        inter = ra.intersected(rb)
        assert inter.width() <= 1e-6 or inter.height() <= 1e-6, f"{a} overlaps {b}"


def item_of_scene(c: Controller, nid: str) -> NodeItem:
    it = c.scene.node_item(nid)
    assert it is not None
    return it


# ------------------------------------------------------------ overlay basics
@pytest.mark.parametrize("zoom", [0.2, 1.0, 3.0])
def test_buttons_constant_screen_size_and_anchors(
    window: MainWindow, qtbot: QtBot, zoom: float
) -> None:
    c = window.controller
    root = c.document.model.root_id
    c.push(RenameCommand(root, RTL_AR))  # RTL name: anchors must still be top-right/below
    window.view.set_zoom(zoom)
    window.view.centerOn(item_of(window, root).sceneBoundingRect().center())
    it = hover_node(window, qtbot, root)
    ov = it.overlay
    assert ov is not None
    add_r, edit_r = btn_vp(window, ov.add_button), btn_vp(window, ov.edit_button)
    aw, ah = ov.add_button.button_size()
    ew, eh = ov.edit_button.button_size()
    assert add_r.width() == pytest.approx(aw, abs=TOL)
    assert add_r.height() == pytest.approx(ah, abs=TOL)
    assert edit_r.width() == pytest.approx(ew, abs=TOL)
    assert edit_r.height() == pytest.approx(eh, abs=TOL)
    box = box_vp(window, it)
    # + Child: below the box, horizontally centred.
    assert add_r.top() >= box.bottom() - TOL
    assert add_r.top() - box.bottom() <= 10
    assert add_r.center().x() == pytest.approx(box.center().x(), abs=TOL)
    # Edit: on the top-right corner.
    assert edit_r.center().x() == pytest.approx(box.right(), abs=TOL)
    assert edit_r.center().y() == pytest.approx(box.top(), abs=TOL)


def test_button_size_identical_across_zooms(window: MainWindow, qtbot: QtBot) -> None:
    root = window.controller.document.model.root_id
    sizes = []
    for z in (0.2, 1.0, 3.0):
        window.view.set_zoom(z)
        it = hover_node(window, qtbot, root)
        ov = it.overlay
        assert ov is not None
        r = btn_vp(window, ov.add_button)
        sizes.append((round(r.width()), round(r.height())))
    assert len(set(sizes)) == 1, sizes


def test_hide_after_150ms_not_before(window: MainWindow, qtbot: QtBot) -> None:
    root = window.controller.document.model.root_id
    it = hover_node(window, qtbot, root)
    box = box_vp(window, it)
    # leave to an empty point far from box and buttons
    far = QPoint(int(box.left()) - 150, int(box.top()) - 150)
    if far.x() < 2 or far.y() < 2:
        far = QPoint(2, 2)
    t0 = time.monotonic()
    move(window, qtbot, far)
    qtbot.wait(80)
    assert it.overlay_visible(), "hidden before the 150 ms delay"
    qtbot.waitUntil(lambda: not it.overlay_visible(), timeout=1000)
    assert time.monotonic() - t0 >= 0.14


def test_leave_box_then_reenter_via_button_keeps_overlay(window: MainWindow, qtbot: QtBot) -> None:
    root = window.controller.document.model.root_id
    it = hover_node(window, qtbot, root)
    ov = it.overlay
    assert ov is not None
    box = box_vp(window, it)
    add_r = btn_vp(window, ov.add_button)
    # step into the gap between the box and the + Child button (outside both)
    gap_y = int((box.bottom() + add_r.top()) / 2)
    gap = QPoint(int(box.center().x()) - int(add_r.width()), gap_y + 1)
    move(window, qtbot, QPoint(gap.x(), int(box.bottom()) + 2))
    move(window, qtbot, add_r.center().toPoint())
    qtbot.wait(300)
    assert it.overlay_visible()
    assert ov.add_button.is_hovered
    # leave the button: hides after the delay
    move(window, qtbot, QPoint(2, 2))
    qtbot.waitUntil(lambda: not it.overlay_visible(), timeout=1000)


def test_only_one_overlay_visible_after_moving_between_nodes(
    window: MainWindow, qtbot: QtBot
) -> None:
    c = window.controller
    root = c.document.model.root_id
    a, b = AddChildCommand(root, "a"), AddChildCommand(root, "b")
    c.push(a)
    c.push(b)
    ia = hover_node(window, qtbot, a.node_id)
    move(window, qtbot, box_vp(window, item_of(window, b.node_id)).center().toPoint())
    assert item_of(window, b.node_id).overlay_visible()
    qtbot.waitUntil(lambda: not ia.overlay_visible(), timeout=1000)
    visible = [i for i in window.scene.node_items().values() if i.overlay_visible()]
    assert visible == [item_of(window, b.node_id)]


def test_overlay_does_not_change_layout_or_scene_extent(window: MainWindow, qtbot: QtBot) -> None:
    c = window.controller
    root = c.document.model.root_id
    c.push(AddChildCommand(root, "a"))
    rect_before = window.scene.content_rect()
    runs = c.pipeline_runs
    hover_node(window, qtbot, root)
    assert window.scene.content_rect() == rect_before
    assert c.pipeline_runs == runs  # hovering never runs the pipeline
    assert not c.undo_stack.can_undo() or c.undo_stack.undo_count == 1


# --------------------------------------------------------------- + Child flow
def test_click_add_exactly_once_through_pipeline(window: MainWindow, qtbot: QtBot) -> None:
    c = window.controller
    model = c.document.model
    root = model.root_id
    runs = c.pipeline_runs
    pushed: list[object] = []
    real_push = c.undo_stack.push

    def spy(cmd: object) -> bool:
        pushed.append(cmd)
        return real_push(cmd)  # type: ignore[arg-type]

    c.undo_stack.push = spy  # type: ignore[method-assign]
    new_id = click_add(window, qtbot, root)
    assert len(pushed) == 1 and isinstance(pushed[0], AddChildCommand)
    assert c.pipeline_runs == runs + 1
    assert c.undo_stack.undo_count == 1
    assert model.node(root).children[-1] == new_id
    assert model.node(new_id).name == ""
    model.check_invariants()
    assert_geometry_matches_layout(c)
    # the new node is the only selected node and is in edit mode with focus
    assert window.scene.selected_node_id() == new_id
    assert window.scene.editing_node_id == new_id
    assert item_of(window, new_id).is_editing
    assert window.scene.focusItem() is item_of(window, new_id).text_item


def test_added_child_appended_last_preserving_order(window: MainWindow, qtbot: QtBot) -> None:
    c = window.controller
    model = c.document.model
    root = model.root_id
    ids = [click_add(window, qtbot, root) for _ in range(4)]
    assert model.node(root).children == ids
    xs = [item_of(window, i).pos().x() for i in ids]
    assert xs == sorted(xs)


def test_button_overlapping_lower_row_targets_hovered_node(
    window: MainWindow, qtbot: QtBot
) -> None:
    """At 0.2x the + Child button (device px) overlaps the child row; it must still
    add to the hovered parent, not to the box underneath."""
    c = window.controller
    model = c.document.model
    root = model.root_id
    a = AddChildCommand(root, "a")
    c.push(a)
    window.view.set_zoom(0.2)
    window.view.centerOn(item_of(window, root).sceneBoundingRect().center())
    it = hover_node(window, qtbot, root)
    ov = it.overlay
    assert ov is not None
    add_r = btn_vp(window, ov.add_button)
    child_box = box_vp(window, item_of(window, a.node_id))
    assert add_r.intersects(child_box), "precondition: button overlaps the child row"
    new_id = click_add(window, qtbot, root)
    assert model.parent_of(new_id) == root
    assert model.node(a.node_id).children == []


@pytest.mark.parametrize("name", [RTL_AR, RTL_HE, CJK, DEVANAGARI, ZWJ, COMBINING, "a\nb"])
def test_add_under_unicode_parent(window: MainWindow, qtbot: QtBot, name: str) -> None:
    c = window.controller
    model = c.document.model
    root = model.root_id
    c.push(RenameCommand(root, name))
    new_id = click_add(window, qtbot, root)
    assert model.node(root).name == name  # verbatim, no normalisation
    assert item_of(window, root).text_item.toPlainText() == name
    assert model.parent_of(new_id) == root
    assert_geometry_matches_layout(c)


def test_many_random_ui_adds_no_overlap(window: MainWindow, qtbot: QtBot) -> None:
    c = window.controller
    model = c.document.model
    rng = random.Random(55)
    names = [RTL_AR, CJK, "x" * 60, ZWJ, "line\nline\nline", ""]
    ids = [model.root_id]
    for i in range(25):
        parent = rng.choice(ids)
        new_id = window.add_child(parent)  # same entry point the button uses
        assert new_id is not None
        ids.append(new_id)
        if i % 3 == 0:
            c.push(RenameCommand(new_id, names[i % len(names)]))
    # a few real clicks on random nodes
    for _ in range(5):
        ids.append(click_add(window, qtbot, rng.choice(ids)))
    model.check_invariants()
    assert len(model) == 31
    window.scene.finish_animation()
    assert_geometry_matches_layout(c)


# ------------------------------------------------------------------ animation
def test_animation_is_cosmetic_only(window: MainWindow, qtbot: QtBot) -> None:
    c = window.controller
    model = c.document.model
    root = model.root_id
    a, b = AddChildCommand(root, "a"), AddChildCommand(root, "b")
    c.push(a)
    c.push(b)
    a1 = AddChildCommand(a.node_id, "a1")
    c.push(a1)  # a second child under a widens a's subtree, so b and root move
    snapshot = [(n.id, n.name, n.parent_id, list(n.children)) for n in model.nodes()]
    t0 = time.monotonic()
    new_id = click_add(window, qtbot, a.node_id)
    assert window.scene.animation.duration() == MOVE_ANIMATION_MS == 150
    # positions final at once
    assert_geometry_matches_layout(c)
    for nid, it in window.scene.node_items().items():
        n = model.node(nid)
        assert (it.pos().x(), it.pos().y()) == (n.x, n.y)
    # model only gained the new child
    after = [(n.id, n.name, n.parent_id, list(n.children)) for n in model.nodes()]
    assert len(after) == len(snapshot) + 1
    assert model.node(a.node_id).children == [a1.node_id, new_id]
    moving = [i for i in window.scene.node_items().values() if i.visual_offset() != (0.0, 0.0)]
    assert moving, "existing nodes should animate"
    assert item_of(window, new_id).visual_offset() == (0.0, 0.0)  # appears in place
    qtbot.waitUntil(lambda: not window.scene.is_animating(), timeout=2000)
    assert time.monotonic() - t0 >= 0.12
    for it in window.scene.node_items().values():
        assert it.visual_offset() == (0.0, 0.0)
        assert it.transform().isIdentity()
    for cid, edge in window.scene.edge_items().items():
        child = item_of(window, cid)
        end = QPointF(child.pos().x() + child.box_size()[0] / 2, child.pos().y())
        assert edge.points[-1] == end
        assert edge.drawn_points == edge.points


# ---------------------------------------------------------------- auto-scroll
def test_auto_scroll_to_new_node_at_3x(window: MainWindow, qtbot: QtBot) -> None:
    c = window.controller
    model = c.document.model
    root = model.root_id
    leaves = []
    for i in range(12):
        cmd = AddChildCommand(root, f"child {i}")
        c.push(cmd)
        leaves.append(cmd.node_id)
    window.view.set_zoom(3.0)
    far = leaves[-1]
    new_id = click_add(window, qtbot, far)  # hovering scrolls to far; adding puts child below
    vp = QRectF(window.view.viewport().rect())
    assert vp.contains(box_vp(window, item_of(window, new_id)))
    assert window.view.zoom() == pytest.approx(3.0)  # scrolls, never zooms
    # and via the API when the new node starts offscreen
    window.view.centerOn(item_of(window, leaves[0]).sceneBoundingRect().center())
    new2 = window.add_child(leaves[-2])
    assert new2 is not None
    assert vp.contains(box_vp(window, item_of(window, new2)))


# ------------------------------------------------------------------- keyboard
def test_tab_adds_child_to_selected_and_shift_tab_does_not(
    window: MainWindow, qtbot: QtBot
) -> None:
    c = window.controller
    model = c.document.model
    root = model.root_id
    # M6: a new window starts with its root selected and in edit mode. Cancel the
    # edit (Esc) and clear the selection (Esc) to start from "nothing selected".
    assert window.scene.editing_node_id == root
    window.view.setFocus()
    key(window, Qt.Key.Key_Escape)
    assert window.scene.editing_node_id is None
    key(window, Qt.Key.Key_Escape)
    assert window.scene.selected_node_id() is None
    key(window, Qt.Key.Key_Tab)
    assert len(model) == 1  # nothing selected
    window.scene.select_node(root)
    key(window, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
    key(window, Qt.Key.Key_Tab, Qt.KeyboardModifier.ControlModifier)
    assert len(model) == 1
    key(window, Qt.Key.Key_Tab)
    assert len(model) == 2
    first = model.node(root).children[0]
    assert window.scene.editing_node_id == first
    key(window, Qt.Key.Key_Tab)  # while editing: child of the edited node
    assert len(model) == 3
    assert (
        model.node(first).children and window.scene.editing_node_id == model.node(first).children[0]
    )
    assert c.undo_stack.undo_count == 2


def test_tab_with_two_selected_does_nothing(window: MainWindow) -> None:
    c = window.controller
    model = c.document.model
    root = model.root_id
    a = AddChildCommand(root, "a")
    c.push(a)
    item_of(window, root).setSelected(True)
    item_of(window, a.node_id).setSelected(True)
    window.view.setFocus()
    key(window, Qt.Key.Key_Tab)
    assert len(model) == 2


# --------------------------------------------------------- M5/M6 edit boundary
def test_typed_text_reaches_model_only_on_commit(window: MainWindow, qtbot: QtBot) -> None:
    """M5 guard updated for M6: typing alone never mutates the model; Enter commits
    exactly once through a RenameCommand; Esc on the next edit cancels."""
    c = window.controller
    model = c.document.model
    root = model.root_id
    new_id = click_add(window, qtbot, root)
    runs, undo = c.pipeline_runs, c.undo_stack.undo_count
    qtbot.keyClicks(window.view, "Zo")  # QTest.keyClicks only handles ASCII
    for ch in ("\u00eb", "\u0645"):
        QApplication.sendEvent(
            window.view,
            QKeyEvent(QEvent.Type.KeyPress, 0, Qt.KeyboardModifier.NoModifier, ch),
        )
    shown = item_of(window, new_id).text_item.toPlainText()
    assert shown == "Zo\u00eb\u0645"  # the editor really received the keys
    assert model.node(new_id).name == ""  # typing alone reaches nothing
    assert c.pipeline_runs == runs and c.undo_stack.undo_count == undo
    qtbot.keyClick(window.view, Qt.Key.Key_Return)
    assert model.node(new_id).name == "Zo\u00eb\u0645"
    assert c.pipeline_runs == runs + 1 and c.undo_stack.undo_count == undo + 1
    assert window.scene.editing_node_id is None
    # A second edit cancelled with Esc changes nothing.
    window.edit_node(new_id)
    qtbot.keyClicks(window.view, "xyz")
    qtbot.keyClick(window.view, Qt.Key.Key_Escape)
    assert model.node(new_id).name == "Zo\u00eb\u0645"
    assert item_of(window, new_id).text_item.toPlainText() == "Zo\u00eb\u0645"
    assert c.undo_stack.undo_count == undo + 1


def test_edit_button_no_mutation_no_pipeline(window: MainWindow, qtbot: QtBot) -> None:
    c = window.controller
    model = c.document.model
    root = model.root_id
    c.push(RenameCommand(root, RTL_HE))
    runs, undo = c.pipeline_runs, c.undo_stack.undo_count
    click_button(window, qtbot, root, "edit")
    assert window.scene.editing_node_id == root
    assert window.scene.selected_node_id() == root
    assert item_of(window, root).is_editing
    assert c.pipeline_runs == runs and c.undo_stack.undo_count == undo
    assert model.node(root).name == RTL_HE


# ------------------------------------------------------------------ read-only
def test_read_only_refuses_add_and_edit_via_ui(qtbot: QtBot) -> None:
    doc = TreeDocument.new()
    doc.read_only = True
    w = MainWindow(doc)
    qtbot.addWidget(w)
    w.resize(900, 600)
    w.show()
    qtbot.waitExposed(w)
    model = doc.model
    root = model.root_id
    runs = w.controller.pipeline_runs
    it = hover_node(w, qtbot, root)
    ov = it.overlay
    assert ov is not None
    p = btn_vp(w, ov.add_button).center().toPoint()
    move(w, qtbot, p)
    qtbot.mouseClick(w.view.viewport(), Qt.MouseButton.LeftButton, pos=p)
    assert len(model) == 1
    w.scene.select_node(root)
    w.view.setFocus()
    key(w, Qt.Key.Key_Tab)
    assert len(model) == 1
    assert w.add_child(root) is None
    hover_node(w, qtbot, root)
    pe = btn_vp(w, ov.edit_button).center().toPoint()
    move(w, qtbot, pe)
    qtbot.mouseClick(w.view.viewport(), Qt.MouseButton.LeftButton, pos=pe)
    assert w.scene.editing_node_id is None
    assert w.controller.pipeline_runs == runs
    assert not w.controller.undo_stack.can_undo()


# --------------------------------------------------------- lifetime / undo
def test_pending_hide_timer_after_node_removed_by_undo(window: MainWindow, qtbot: QtBot) -> None:
    c = window.controller
    model = c.document.model
    root = model.root_id
    new_id = click_add(window, qtbot, root)
    window.scene.finish_animation()
    it = hover_node(window, qtbot, new_id)
    ov = it.overlay
    assert ov is not None
    move(window, qtbot, QPoint(2, 2))
    assert ov.hide_timer.isActive()
    assert c.undo_stack.undo()
    assert len(model) == 1
    assert window.scene.node_item(new_id) is None
    assert window.scene.editing_node_id is None
    qtbot.wait(300)  # timer firing after removal must not crash or touch other nodes
    assert_geometry_matches_layout(c)
    # the app still works afterwards
    again = click_add(window, qtbot, root)
    assert model.parent_of(again) == root


def test_undo_redo_do_not_animate_or_edit(window: MainWindow, qtbot: QtBot) -> None:
    c = window.controller
    root = c.document.model.root_id
    c.push(AddChildCommand(root, "a"))
    click_add(window, qtbot, root)
    window.scene.finish_animation()
    assert c.undo_stack.undo()
    assert not window.scene.is_animating()
    assert c.undo_stack.redo()
    assert not window.scene.is_animating()
    assert window.scene.editing_node_id is None


# --------------------------------------------------------------- architecture
def _calls(path: Path) -> list[tuple[str, int]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            out.append((name, node.lineno))
    return out


def test_pipeline_stages_called_only_from_controller() -> None:
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        for name, line in _calls(path):
            if name in {"measure", "compute", "_request_save", "request_save"}:
                assert rel in {"controller.py"}, f"{rel}:{line} calls {name}"
            if name == "sync":
                assert rel == "controller.py", f"{rel}:{line} calls sync"


def test_model_primitives_only_in_commands() -> None:
    primitives = {"insert_node", "remove_leaf", "set_name"}
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        if rel in {"core/commands.py", "core/model.py", "core/schema.py"}:
            continue
        for name, line in _calls(path):
            assert name not in primitives, f"{rel}:{line} calls {name}"


def test_ui_never_pushes_to_undo_stack_directly() -> None:
    for path in (SRC / "ui").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "undo_stack" not in text and "UndoStack" not in text, path.name
        assert "AddChildCommand" not in text and "RenameCommand" not in text, path.name


def test_no_qt_in_core() -> None:
    for path in (SRC / "core").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            mods: list[str] = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module]
            for m in mods:
                assert not m.startswith(("PySide", "PyQt", "shiboken")), f"{path.name}: {m}"
