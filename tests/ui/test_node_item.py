"""Tests for NodeItem, EdgeItem, TreeScene and TreeView (M4 to M6), offscreen."""

from __future__ import annotations

import itertools
import math

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QKeyEvent, QMouseEvent, QPainter, QWheelEvent
from PySide6.QtWidgets import QApplication, QGraphicsItem
from pytestqt.qtbot import QtBot

from gentree.core.layout import DEFAULT_CONFIG, box_size_for_content, clamp_size, compute
from gentree.core.model import Node, TreeModel, new_node_id
from gentree.core.schema import ViewState
from gentree.ui import theme
from gentree.ui.edge_item import EdgeItem
from gentree.ui.node_item import HOVER_HIDE_DELAY_MS, NodeItem, OverlayButton, editor_text
from gentree.ui.tree_scene import MOVE_ANIMATION_MS, TreeScene
from gentree.ui.tree_view import MAX_ZOOM, MIN_ZOOM, TreeView, clamp_zoom

CFG = DEFAULT_CONFIG


@pytest.fixture
def app(qapp: QApplication) -> QApplication:
    return qapp


def make_tree(parents: list[int], names: list[str] | None = None) -> tuple[TreeModel, list[str]]:
    ids = [new_node_id() for _ in range(len(parents) + 1)]
    labels = names or [f"n{i}" for i in range(len(ids))]
    nodes = [Node(id=ids[0], name=labels[0 % len(labels)])]
    for i, p in enumerate(parents):
        nodes.append(Node(id=ids[i + 1], name=labels[(i + 1) % len(labels)], parent_id=ids[p]))
    by_id = {n.id: n for n in nodes}
    for n in nodes[1:]:
        assert n.parent_id is not None
        by_id[n.parent_id].children.append(n.id)
    return TreeModel.from_nodes(nodes), ids


def synced_scene(model: TreeModel) -> TreeScene:
    scene = TreeScene()
    sizes = scene.measure(model)
    scene.sync(model, compute(model, sizes, CFG))
    return scene


# ------------------------------------------------------------------ NodeItem
def test_empty_node_is_min_box(app: QApplication) -> None:
    item = NodeItem(new_node_id(), "")
    assert item.box_size() == (CFG.min_box_w, CFG.min_box_h)
    assert item.box_rect().topLeft() == QPointF(0, 0)


def test_box_size_matches_layout_helpers(app: QApplication) -> None:
    for name in ["Ann", "A much longer name than fits " * 4, "a\nb\nc", ""]:
        item = NodeItem(new_node_id(), name)
        size = item.box_size()
        assert clamp_size(size, CFG) == size
        doc = item.text_item.document()
        assert size[1] == max(CFG.min_box_h, doc.size().height() + 2 * CFG.padding)
        assert CFG.min_box_w <= size[0] <= CFG.max_box_w


def test_long_name_wraps_within_max_width(app: QApplication) -> None:
    item = NodeItem(new_node_id(), "W" * 200)
    w, h = item.box_size()
    assert w <= CFG.max_box_w
    assert h > CFG.min_box_h
    doc = item.text_item.document()
    assert doc.textWidth() <= CFG.max_box_w - 2 * CFG.padding
    assert doc.size().width() <= CFG.max_box_w - 2 * CFG.padding + 0.5
    # the text block sits inside the box
    tr = item.text_item.mapRectToParent(item.text_item.boundingRect())
    assert item.box_rect().adjusted(-0.5, -0.5, 0.5, 0.5).contains(tr)


def test_medium_name_widens_box(app: QApplication) -> None:
    short = NodeItem(new_node_id(), "Al").box_size()[0]
    wide = NodeItem(new_node_id(), "Bartholomew Montgomery-Smythe").box_size()[0]
    assert short == CFG.min_box_w
    assert CFG.min_box_w < wide <= CFG.max_box_w


def test_text_is_vertically_centred(app: QApplication) -> None:
    item = NodeItem(new_node_id(), "Ann")
    doc_h = item.text_item.document().size().height()
    top = item.text_item.pos().y()
    assert top == pytest.approx((item.box_size()[1] - doc_h) / 2)
    assert item.text_item.pos().x() == CFG.padding


def test_newlines_make_taller_box(app: QApplication) -> None:
    one = NodeItem(new_node_id(), "a").box_size()[1]
    many = NodeItem(new_node_id(), "a\nb\nc\nd").box_size()[1]
    assert many > one


def test_set_label_reports_size_change(app: QApplication) -> None:
    item = NodeItem(new_node_id(), "a")
    assert item.set_label("a") is False
    assert item.set_label("b") is False  # same min box
    assert item.set_label("x" * 100) is True
    assert item.label == "x" * 100


@pytest.mark.parametrize(
    "key",
    ["arabic", "hebrew", "cjk", "cyrillic", "devanagari", "zwj_emoji", "mixed_bidi", "astral"],
)
def test_unicode_label_verbatim(app: QApplication, unicode_names: dict[str, str], key: str) -> None:
    name = unicode_names[key]
    item = NodeItem(new_node_id(), name)
    assert item.text_item.toPlainText() == name
    assert item.label == name


def test_combining_marks_rendered_verbatim(
    app: QApplication, unicode_names: dict[str, str]
) -> None:
    for key in ("combining_decomposed", "combining_precomposed"):
        item = NodeItem(new_node_id(), unicode_names[key])
        assert item.text_item.toPlainText() == unicode_names[key]


@pytest.mark.parametrize(
    ("key", "direction"),
    [
        ("arabic", Qt.LayoutDirection.RightToLeft),
        ("hebrew", Qt.LayoutDirection.RightToLeft),
        ("cyrillic", Qt.LayoutDirection.LeftToRight),
        ("cjk", Qt.LayoutDirection.LeftToRight),
    ],
)
def test_auto_text_direction(
    app: QApplication, unicode_names: dict[str, str], key: str, direction: Qt.LayoutDirection
) -> None:
    item = NodeItem(new_node_id(), unicode_names[key])
    doc = item.text_item.document()
    assert doc.defaultTextOption().textDirection() == Qt.LayoutDirection.LayoutDirectionAuto
    assert doc.firstBlock().textDirection() == direction


def test_rtl_per_paragraph(app: QApplication) -> None:
    item = NodeItem(new_node_id(), "John\nمحمد")
    doc = item.text_item.document()
    first = doc.firstBlock()
    assert first.textDirection() == Qt.LayoutDirection.LeftToRight
    assert first.next().textDirection() == Qt.LayoutDirection.RightToLeft


def test_root_has_accent_border(app: QApplication) -> None:
    root = NodeItem(new_node_id(), "r", is_root=True)
    child = NodeItem(new_node_id(), "c")
    assert root.border_pen().color() == theme.root_border()
    assert child.border_pen().color() == theme.node_border()
    assert root.border_pen().color() != child.border_pen().color()
    assert root.border_pen().widthF() > child.border_pen().widthF()
    assert theme.NODE_CORNER_RADIUS == 8


def test_node_paints_without_error(app: QApplication, unicode_names: dict[str, str]) -> None:
    model, _ = make_tree([0, 0, 1, 1, 2], list(unicode_names.values()))
    scene = synced_scene(model)
    rect = scene.sceneRect()
    image = QImage(int(rect.width()) + 2, int(rect.height()) + 2, QImage.Format.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    scene.render(painter)
    painter.end()
    # something was drawn
    assert any(image.pixel(x, y) != 0 for x in range(0, image.width(), 7) for y in (10, 20, 30))


# ------------------------------------------------------------------ TreeScene
def test_scene_items_match_layout(app: QApplication) -> None:
    model, ids = make_tree([0, 0, 1, 1, 1, 2])
    scene = TreeScene()
    sizes = scene.measure(model)
    positions = compute(model, sizes, CFG)
    scene.sync(model, positions)
    assert set(scene.node_items()) == set(ids)
    assert set(scene.edge_items()) == set(ids[1:])
    for nid, (x, y) in positions.items():
        item = scene.node_item(nid)
        assert item is not None
        assert (item.pos().x(), item.pos().y()) == (x, y)
        assert item.box_size() == sizes[nid]
        assert item.is_root == (nid == model.root_id)


def test_edges_are_orthogonal_elbows_below_nodes(app: QApplication) -> None:
    model, _ids = make_tree([0, 0, 0, 1, 1, 3], ["root", "a\nb\nc", "x", "y" * 80])
    scene = synced_scene(model)
    for node in model.nodes():
        if node.parent_id is None:
            continue
        edge = scene.edge_item(node.id)
        parent = scene.node_item(node.parent_id)
        child = scene.node_item(node.id)
        assert edge is not None and parent is not None and child is not None
        assert edge.zValue() < parent.zValue() and edge.zValue() < child.zValue()
        pts = edge.points
        p_rect = parent.box_rect().translated(parent.pos())
        c_rect = child.box_rect().translated(child.pos())
        assert pts[0] == QPointF(p_rect.center().x(), p_rect.bottom())
        assert pts[-1] == QPointF(c_rect.center().x(), c_rect.top())
        for a, b in itertools.pairwise(pts):
            assert a.x() == b.x() or a.y() == b.y()
        bus = pts[1].y()
        assert p_rect.bottom() <= bus <= c_rect.top()
        # the elbow never crosses any node box
        for other in scene.node_items().values():
            r = other.box_rect().translated(other.pos())
            if other in (parent, child):
                continue
            assert not (r.top() < bus < r.bottom() and r.left() < pts[1].x() < r.right())


def test_sync_removes_stale_items(app: QApplication) -> None:
    model, _ids = make_tree([0, 0, 1])
    scene = synced_scene(model)
    smaller, _ = make_tree([0])
    sizes = scene.measure(smaller)
    scene.sync(smaller, compute(smaller, sizes, CFG))
    assert set(scene.node_items()) == set(smaller.iter_preorder())
    assert len(scene.edge_items()) == 1
    assert all(i.scene() is scene for i in scene.node_items().values())
    assert len([i for i in scene.items() if isinstance(i, NodeItem | EdgeItem)]) == 3


def test_scene_reuses_items(app: QApplication) -> None:
    model, ids = make_tree([0, 0])
    scene = synced_scene(model)
    before = scene.node_item(ids[1])
    sizes = scene.measure(model)
    scene.sync(model, compute(model, sizes, CFG))
    assert scene.node_item(ids[1]) is before


def test_synced_signal(app: QApplication, qtbot: QtBot) -> None:
    model, _ = make_tree([0])
    scene = TreeScene()
    sizes = scene.measure(model)
    with qtbot.waitSignal(scene.synced, timeout=1000):
        scene.sync(model, compute(model, sizes, CFG))


def test_measure_uses_box_size_for_content(app: QApplication) -> None:
    model, ids = make_tree([0], ["Anna", "B"])
    scene = TreeScene()
    sizes = scene.measure(model)
    for nid in ids:
        item = scene.node_item(nid)
        assert item is not None
        doc = item.text_item.document()
        doc.setTextWidth(-1)
        expected = box_size_for_content(math.ceil(doc.idealWidth()), doc.size().height(), CFG)
        assert sizes[nid] == expected


# ------------------------------------------------------------------ TreeView
@pytest.fixture
def view(qtbot: QtBot) -> TreeView:
    model, _ = make_tree([0] * 4 + [1] * 3 + [2] * 3)
    scene = synced_scene(model)
    v = TreeView(scene)
    qtbot.addWidget(v)
    v.resize(600, 400)
    v.show()
    qtbot.waitExposed(v)
    return v


def wheel(view: TreeView, delta: int, mods: Qt.KeyboardModifier) -> None:
    pos = QPointF(view.viewport().rect().center())
    event = QWheelEvent(
        pos,
        QPointF(view.viewport().mapToGlobal(pos.toPoint())),
        QPoint(0, 0),
        QPoint(0, delta),
        Qt.MouseButton.NoButton,
        mods,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(view.viewport(), event)


def mouse(view: TreeView, kind: QEvent.Type, pos: QPoint, button: Qt.MouseButton) -> None:
    buttons = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else button
    event = QMouseEvent(
        kind,
        QPointF(pos),
        QPointF(view.viewport().mapToGlobal(pos)),
        button if kind != QEvent.Type.MouseMove else Qt.MouseButton.NoButton,
        buttons,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(view.viewport(), event)


def scroll_pos(view: TreeView) -> tuple[int, int]:
    return view.horizontalScrollBar().value(), view.verticalScrollBar().value()


def test_clamp_zoom() -> None:
    assert clamp_zoom(10) == MAX_ZOOM == 3.0
    assert clamp_zoom(0.01) == MIN_ZOOM == 0.2
    assert clamp_zoom(1.5) == 1.5
    for bad in (0.0, -1.0, float("nan"), float("inf")):
        assert clamp_zoom(bad) == 1.0


def test_set_zoom_clamped(view: TreeView) -> None:
    assert view.set_zoom(100) == 3.0
    assert view.zoom() == pytest.approx(3.0)
    assert view.set_zoom(0.001) == 0.2
    assert view.zoom() == pytest.approx(0.2)


def test_ctrl_wheel_zooms_and_clamps(view: TreeView) -> None:
    start = view.zoom()
    wheel(view, 120, Qt.KeyboardModifier.ControlModifier)
    assert view.zoom() > start
    wheel(view, -240, Qt.KeyboardModifier.ControlModifier)
    assert view.zoom() < start
    for _ in range(60):
        wheel(view, 120, Qt.KeyboardModifier.ControlModifier)
    assert view.zoom() == pytest.approx(MAX_ZOOM)
    for _ in range(80):
        wheel(view, -120, Qt.KeyboardModifier.ControlModifier)
    assert view.zoom() == pytest.approx(MIN_ZOOM)


def test_ctrl_wheel_keeps_point_under_cursor(view: TreeView) -> None:
    centre = view.viewport().rect().center()
    before = view.mapToScene(centre)
    wheel(view, 120, Qt.KeyboardModifier.ControlModifier)
    after = view.mapToScene(centre)
    assert after.x() == pytest.approx(before.x(), abs=2 / view.zoom())
    assert after.y() == pytest.approx(before.y(), abs=2 / view.zoom())


def test_plain_wheel_does_not_zoom(view: TreeView) -> None:
    start = view.zoom()
    wheel(view, 120, Qt.KeyboardModifier.NoModifier)
    assert view.zoom() == start


def test_fit_shows_all_items(view: TreeView) -> None:
    view.set_zoom(3.0)
    view.fit_all()
    assert MIN_ZOOM < view.zoom() < 1.0  # tree wider than the viewport, fits above min zoom
    visible = view.mapToScene(view.viewport().rect()).boundingRect()
    assert visible.contains(view.tree_scene.content_rect())


def test_fit_does_not_magnify_small_tree(qtbot: QtBot) -> None:
    v = TreeView(synced_scene(TreeModel()))
    qtbot.addWidget(v)
    v.resize(800, 600)
    v.show()
    v.fit_all()
    assert v.zoom() == pytest.approx(1.0)


def test_fit_huge_tree_clamps_to_min_zoom(qtbot: QtBot) -> None:
    model, _ = make_tree([0] * 300)
    v = TreeView(synced_scene(model))
    qtbot.addWidget(v)
    v.resize(400, 300)
    v.show()
    v.fit_all()
    assert v.zoom() == pytest.approx(MIN_ZOOM)


def test_middle_mouse_pans(view: TreeView) -> None:
    view.set_zoom(2.0)
    start = scroll_pos(view)
    p = QPoint(300, 200)
    mouse(view, QEvent.Type.MouseButtonPress, p, Qt.MouseButton.MiddleButton)
    assert view.is_panning()
    mouse(view, QEvent.Type.MouseMove, p + QPoint(-50, -30), Qt.MouseButton.MiddleButton)
    mouse(view, QEvent.Type.MouseButtonRelease, p + QPoint(-50, -30), Qt.MouseButton.MiddleButton)
    assert not view.is_panning()
    assert scroll_pos(view) == (start[0] + 50, start[1] + 30)


def test_space_drag_pans(view: TreeView) -> None:
    view.set_zoom(2.0)
    view.setFocus()
    QApplication.sendEvent(
        view, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
    )
    start = scroll_pos(view)
    p = QPoint(300, 200)
    mouse(view, QEvent.Type.MouseButtonPress, p, Qt.MouseButton.LeftButton)
    mouse(view, QEvent.Type.MouseMove, p + QPoint(40, 25), Qt.MouseButton.LeftButton)
    mouse(view, QEvent.Type.MouseButtonRelease, p + QPoint(40, 25), Qt.MouseButton.LeftButton)
    assert scroll_pos(view) == (start[0] - 40, start[1] - 25)
    QApplication.sendEvent(
        view, QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
    )
    # without space, a left drag does not pan
    start = scroll_pos(view)
    mouse(view, QEvent.Type.MouseButtonPress, p, Qt.MouseButton.LeftButton)
    assert not view.is_panning()
    mouse(view, QEvent.Type.MouseMove, p + QPoint(40, 25), Qt.MouseButton.LeftButton)
    mouse(view, QEvent.Type.MouseButtonRelease, p + QPoint(40, 25), Qt.MouseButton.LeftButton)
    assert scroll_pos(view) == start


def test_can_pan_small_tree(qtbot: QtBot) -> None:
    """The scene rect extends one viewport beyond the content, so even a single node can pan."""
    v = TreeView(synced_scene(TreeModel()))
    qtbot.addWidget(v)
    v.resize(600, 400)
    v.show()
    start = scroll_pos(v)
    p = QPoint(300, 200)
    mouse(v, QEvent.Type.MouseButtonPress, p, Qt.MouseButton.MiddleButton)
    mouse(v, QEvent.Type.MouseMove, p + QPoint(30, 30), Qt.MouseButton.MiddleButton)
    mouse(v, QEvent.Type.MouseButtonRelease, p + QPoint(30, 30), Qt.MouseButton.MiddleButton)
    assert scroll_pos(v) != start


def test_apply_view_state_clamps_zoom(view: TreeView) -> None:
    view.apply_view_state(ViewState(zoom=50.0, center_x=10.0, center_y=20.0))
    assert view.zoom() == pytest.approx(3.0)
    view.apply_view_state(ViewState(zoom=0.0001))
    assert view.zoom() == pytest.approx(0.2)
    view.apply_view_state(ViewState(zoom=1.25, center_x=200.0, center_y=150.0))
    state = view.view_state()
    assert state.zoom == pytest.approx(1.25)
    assert state.center_x == pytest.approx(200.0, abs=2)
    assert state.center_y == pytest.approx(150.0, abs=2)


# ------------------------------------------------------------- M5: hover overlay
def vp_rect(view: TreeView, item: OverlayButton) -> QRectF:
    """The button's rectangle in viewport pixels."""
    return item.deviceTransform(view.viewportTransform()).mapRect(item.button_rect())


def vp_box(view: TreeView, node: NodeItem) -> QRectF:
    return view.mapFromScene(node.box_rect().translated(node.pos())).boundingRect().toRectF()


def node_centre_vp(view: TreeView, node: NodeItem) -> QPoint:
    return view.mapFromScene(node.box_rect().translated(node.pos()).center())


def hover(view: TreeView, qtbot: QtBot, pos: QPoint) -> None:
    """Move the pointer to ``pos`` (via a corner, so a move event is always generated)."""
    qtbot.mouseMove(view.viewport(), QPoint(1, 1))
    qtbot.mouseMove(view.viewport(), pos)


def test_node_accepts_hover_and_overlay_is_lazy(app: QApplication) -> None:
    item = NodeItem(new_node_id(), "x")
    assert item.acceptHoverEvents()
    assert item.overlay is None and not item.overlay_visible()
    assert item.childItems() == [item.text_item]  # nothing extra until first hover
    overlay = item.ensure_overlay()
    assert item.ensure_overlay() is overlay
    assert not overlay.isVisible()
    assert overlay.add_button.label == "+ Child"
    assert overlay.edit_button.label == "Edit"


def test_hover_shows_overlay_and_timer_hides_it(view: TreeView, qtbot: QtBot) -> None:
    node = next(iter(view.tree_scene.node_items().values()))
    hover(view, qtbot, node_centre_vp(view, node))
    assert node.overlay_visible()
    assert node.zValue() > 1.0  # drawn above its neighbours while hovered
    overlay = node.overlay
    assert overlay is not None
    assert overlay.hide_timer.interval() == HOVER_HIDE_DELAY_MS == 150
    assert overlay.hide_timer.isSingleShot()
    # leave: still visible right away, hidden once the 150 ms timer fires
    qtbot.mouseMove(view.viewport(), QPoint(2, 2))
    assert node.overlay_visible()
    assert overlay.hide_timer.isActive()
    qtbot.waitUntil(lambda: not node.overlay_visible(), timeout=1000)
    assert node.zValue() == 1.0


def test_hide_timer_duration(view: TreeView, qtbot: QtBot) -> None:
    node = next(iter(view.tree_scene.node_items().values()))
    node.show_overlay()
    overlay = node.overlay
    assert overlay is not None
    overlay.schedule_hide()
    qtbot.wait(60)
    assert node.overlay_visible()
    qtbot.waitUntil(lambda: not node.overlay_visible(), timeout=1000)


def test_reentering_cancels_hide(view: TreeView, qtbot: QtBot) -> None:
    node = next(iter(view.tree_scene.node_items().values()))
    centre = node_centre_vp(view, node)
    hover(view, qtbot, centre)
    qtbot.mouseMove(view.viewport(), QPoint(2, 2))
    overlay = node.overlay
    assert overlay is not None and overlay.hide_timer.isActive()
    qtbot.mouseMove(view.viewport(), centre)
    assert not overlay.hide_timer.isActive()
    qtbot.wait(250)
    assert node.overlay_visible()


def test_moving_onto_buttons_keeps_overlay(view: TreeView, qtbot: QtBot) -> None:
    node = next(iter(view.tree_scene.node_items().values()))
    hover(view, qtbot, node_centre_vp(view, node))
    overlay = node.overlay
    assert overlay is not None
    for button in (overlay.add_button, overlay.edit_button):
        qtbot.mouseMove(view.viewport(), vp_rect(view, button).center().toPoint())
        qtbot.wait(250)
        assert node.overlay_visible()
        assert button.is_hovered


@pytest.mark.parametrize("zoom", [0.2, 0.5, 1.0, 2.0, 3.0])
def test_buttons_positions_and_counter_scaling(view: TreeView, zoom: float) -> None:
    node = next(iter(view.tree_scene.node_items().values()))
    node.show_overlay()
    overlay = node.overlay
    assert overlay is not None
    view.set_zoom(zoom, node.box_rect().translated(node.pos()).center())
    assert view.zoom() == pytest.approx(zoom)
    box = vp_box(view, node)
    add = vp_rect(view, overlay.add_button)
    edit = vp_rect(view, overlay.edit_button)
    # constant on-screen size at every zoom
    for button, r in ((overlay.add_button, add), (overlay.edit_button, edit)):
        w, h = button.button_size()
        assert r.width() == pytest.approx(w, abs=1.0)
        assert r.height() == pytest.approx(h, abs=1.0)
        assert h == theme.BUTTON_HEIGHT
    # + Child: centred below the box
    assert add.center().x() == pytest.approx(box.center().x(), abs=1.5)
    assert add.top() == pytest.approx(box.bottom() + theme.BUTTON_GAP, abs=1.5)
    assert add.top() > box.bottom()
    # Edit: on the top-right corner
    assert edit.center().x() == pytest.approx(box.right(), abs=1.5)
    assert edit.center().y() == pytest.approx(box.top(), abs=1.5)


def test_overlay_follows_box_resize(app: QApplication) -> None:
    item = NodeItem(new_node_id(), "a")
    overlay = item.ensure_overlay()
    item.set_label("A much longer name that widens the box")
    w, h = item.box_size()
    assert overlay.add_button.pos() == QPointF(w / 2, h)
    assert overlay.edit_button.pos() == QPointF(w, 0)


class _Host:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def request_add_child(self, node_id: str) -> None:
        self.calls.append(("add", node_id))

    def request_edit(self, node_id: str) -> None:
        self.calls.append(("edit", node_id))

    def request_commit(self, node_id: str) -> None:
        self.calls.append(("commit", node_id))

    def request_cancel(self, node_id: str) -> None:
        self.calls.append(("cancel", node_id))


def test_buttons_forward_to_host(app: QApplication) -> None:
    host = _Host()
    item = NodeItem("n1", "a", host=host)
    overlay = item.ensure_overlay()
    overlay.add_button.clicked.emit()
    overlay.edit_button.clicked.emit()
    assert host.calls == [("add", "n1"), ("edit", "n1")]
    NodeItem("n2").ensure_overlay().add_button.clicked.emit()  # no host: no-op


def test_scene_reemits_button_clicks(view: TreeView, qtbot: QtBot) -> None:
    scene = view.tree_scene
    node = next(iter(scene.node_items().values()))
    node.show_overlay()
    overlay = node.overlay
    assert overlay is not None
    with qtbot.waitSignal(scene.add_child_requested) as blocker:
        qtbot.mouseClick(
            view.viewport(),
            Qt.MouseButton.LeftButton,
            pos=vp_rect(view, overlay.add_button).center().toPoint(),
        )
    assert blocker.args == [node.node_id]
    with qtbot.waitSignal(scene.edit_requested) as blocker:
        qtbot.mouseClick(
            view.viewport(),
            Qt.MouseButton.LeftButton,
            pos=vp_rect(view, overlay.edit_button).center().toPoint(),
        )
    assert blocker.args == [node.node_id]


def test_press_and_release_outside_button_does_not_click(view: TreeView, qtbot: QtBot) -> None:
    node = next(iter(view.tree_scene.node_items().values()))
    node.show_overlay()
    overlay = node.overlay
    assert overlay is not None
    fired: list[bool] = []
    overlay.add_button.clicked.connect(lambda: fired.append(True))
    r = vp_rect(view, overlay.add_button)
    qtbot.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=r.center().toPoint())
    qtbot.mouseRelease(
        view.viewport(), Qt.MouseButton.LeftButton, pos=r.bottomRight().toPoint() + QPoint(40, 40)
    )
    assert fired == []


# ------------------------------------------------------------- M5: selection
def test_click_selects_node_and_pen_changes(view: TreeView, qtbot: QtBot) -> None:
    scene = view.tree_scene
    items = list(scene.node_items().values())
    target = items[1]
    normal = target.border_pen().color()
    qtbot.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=node_centre_vp(view, target))
    assert scene.selected_node_id() == target.node_id
    assert target.border_pen().color() == theme.selection_border()
    assert target.border_pen().color() != normal
    other = items[2]
    qtbot.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=node_centre_vp(view, other))
    assert scene.selected_node_id() == other.node_id
    assert not target.isSelected()


def test_select_node_is_exclusive(view: TreeView) -> None:
    scene = view.tree_scene
    a, b = list(scene.node_items())[:2]
    scene.select_node(a)
    scene.select_node(b)
    assert scene.selected_node_id() == b
    scene.select_node("missing")
    assert scene.selected_node_id() == b
    node_a = scene.node_item(a)
    assert node_a is not None
    node_a.setSelected(True)
    assert scene.selected_node_id() is None  # two selected: no single target


def test_escape_clears_selection(view: TreeView, qtbot: QtBot) -> None:
    scene = view.tree_scene
    scene.select_node(next(iter(scene.node_items())))
    view.setFocus()
    QApplication.sendEvent(
        view, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    )
    assert scene.selected_node_id() is None


def test_tab_emits_add_child_key(view: TreeView, qtbot: QtBot) -> None:
    with qtbot.waitSignal(view.add_child_key, timeout=500):
        QApplication.sendEvent(
            view, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier)
        )


def test_nodes_not_movable(view: TreeView) -> None:
    for item in view.tree_scene.node_items().values():
        assert not item.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsMovable
        assert item.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsSelectable


# ------------------------------------------------------------- M5: edit hook
def test_begin_and_end_edit(app: QApplication) -> None:
    item = NodeItem(new_node_id(), "Ann")
    assert item.text_item.textInteractionFlags() == Qt.TextInteractionFlag.NoTextInteraction
    item.begin_edit()
    assert item.is_editing
    assert item.text_item.textInteractionFlags() == Qt.TextInteractionFlag.TextEditorInteraction
    assert item.text_item.textCursor().selectedText() == "Ann"
    item.begin_edit()  # idempotent
    item.text_item.setPlainText("typed but not committed")
    item.end_edit()
    assert not item.is_editing
    assert item.text_item.textInteractionFlags() == Qt.TextInteractionFlag.NoTextInteraction
    assert item.text_item.toPlainText() == "Ann"  # M5: no commit (M6)
    assert item.box_size() == NodeItem(new_node_id(), "Ann").box_size()


def test_scene_single_editing_node(view: TreeView) -> None:
    scene = view.tree_scene
    a, b = list(scene.node_items())[:2]
    assert scene.begin_edit(a)
    assert scene.editing_node_id == a
    assert scene.begin_edit(b)
    item_a, item_b = scene.node_item(a), scene.node_item(b)
    assert item_a is not None and item_b is not None
    assert not item_a.is_editing and item_b.is_editing
    assert not scene.begin_edit("missing")
    scene.end_edit()
    assert scene.editing_node_id is None and not item_b.is_editing


# ------------------------------------------------------------- M5: animation
def _sync(scene: TreeScene, model: TreeModel) -> dict[str, tuple[float, float]]:
    positions = compute(model, scene.measure(model), CFG)
    scene.sync(model, positions)
    return positions


def test_animate_moves_keeps_final_positions(app: QApplication, qtbot: QtBot) -> None:
    model, ids = make_tree([0, 0, 1])  # root -> a, b; a -> a1
    scene = TreeScene()
    _sync(scene, model)
    old = {nid: QPointF(scene.node_items()[nid].pos()) for nid in ids}
    model.insert_node(ids[1], new_node_id(), "a2")  # test-only direct mutation
    with scene.animate_moves():
        final = _sync(scene, model)
    assert scene.is_animating()
    assert scene.animation.duration() == MOVE_ANIMATION_MS == 150
    for nid, item in scene.node_items().items():
        # authoritative geometry is final immediately
        assert (item.pos().x(), item.pos().y()) == final[nid]
    moved = [nid for nid in ids if old[nid] != scene.node_items()[nid].pos()]
    assert moved, "fixture should move existing nodes"
    for nid in moved:
        item = scene.node_items()[nid]
        dx, dy = item.visual_offset()
        assert (dx, dy) != (0.0, 0.0)
        drawn = item.sceneBoundingRect().topLeft() - item.boundingRect().topLeft()
        assert drawn.x() == pytest.approx(old[nid].x(), abs=1e-6)
    qtbot.waitUntil(lambda: not scene.is_animating(), timeout=2000)
    for nid, item in scene.node_items().items():
        assert item.visual_offset() == (0.0, 0.0)
        assert item.transform().isIdentity()
        assert item.sceneBoundingRect() == item.boundingRect().translated(item.pos())
        assert (item.pos().x(), item.pos().y()) == final[nid]
    for edge in scene.edge_items().values():
        assert edge.drawn_points == edge.points


def test_new_node_appears_in_place(app: QApplication) -> None:
    model, ids = make_tree([0, 0, 1])
    scene = TreeScene()
    _sync(scene, model)
    new_id = new_node_id()
    model.insert_node(ids[1], new_id, "a2")
    with scene.animate_moves():
        final = _sync(scene, model)
    assert scene.is_animating()
    item = scene.node_items()[new_id]
    assert item.transform().isIdentity()
    assert (item.scenePos().x(), item.scenePos().y()) == final[new_id]


def test_no_animation_outside_block_or_when_disabled(app: QApplication) -> None:
    model, ids = make_tree([0, 0, 1])
    scene = TreeScene()
    _sync(scene, model)
    model.insert_node(ids[1], new_node_id(), "a2")
    _sync(scene, model)
    assert not scene.is_animating()
    scene.animations_enabled = False
    model.insert_node(ids[1], new_node_id(), "a3")
    with scene.animate_moves():
        _sync(scene, model)
    assert not scene.is_animating()
    for item in scene.node_items().values():
        assert item.transform().isIdentity()


def test_edges_follow_animation_and_finish_exactly(app: QApplication, qtbot: QtBot) -> None:
    model, ids = make_tree([0, 0, 1])
    scene = TreeScene()
    _sync(scene, model)
    model.insert_node(ids[1], new_node_id(), "a2")
    with scene.animate_moves():
        _sync(scene, model)
    edge_b = scene.edge_item(ids[2])
    assert edge_b is not None
    assert edge_b.drawn_points != edge_b.points  # b moved: its edge is drawn mid-animation
    qtbot.waitUntil(lambda: not scene.is_animating(), timeout=2000)
    assert edge_b.drawn_points == edge_b.points


def test_interrupted_animation_hands_over(app: QApplication, qtbot: QtBot) -> None:
    model, ids = make_tree([0, 0, 1])
    scene = TreeScene()
    _sync(scene, model)
    for name in ("a2", "a3", "a4"):
        model.insert_node(ids[1], new_node_id(), name)
        with scene.animate_moves():
            final = _sync(scene, model)
        assert scene.is_animating()
    qtbot.waitUntil(lambda: not scene.is_animating(), timeout=2000)
    for nid, item in scene.node_items().items():
        assert (item.pos().x(), item.pos().y()) == final[nid]
        assert item.transform().isIdentity()


def test_content_rect_uses_final_geometry(app: QApplication) -> None:
    model, ids = make_tree([0, 0, 1])
    scene = TreeScene()
    _sync(scene, model)
    model.insert_node(ids[1], new_node_id(), "a2")
    with scene.animate_moves():
        _sync(scene, model)
    expected = QRectF()
    for item in scene.node_items().values():
        expected = expected.united(item.boundingRect().translated(item.pos()))
    assert scene.content_rect() == expected
    scene.finish_animation()
    assert not scene.is_animating()
    assert scene.content_rect() == scene.itemsBoundingRect()


# ------------------------------------------------------------- M6: in-place edit
def _key(item: NodeItem, key: Qt.Key, mods: Qt.KeyboardModifier, text: str = "") -> None:
    event = QKeyEvent(QEvent.Type.KeyPress, key, mods, text)
    item.text_item.keyPressEvent(event)


def test_editor_text_keeps_characters_verbatim(app: QApplication) -> None:
    item = NodeItem("n", "")
    for name in ["a\nb", "a\u00a0b", "a\u2028b", "x\n", "e\u0301", ""]:
        item.text_item.setPlainText(name)
        assert editor_text(item.text_item.document()) == name


def test_edited_text_is_label_when_unchanged(app: QApplication) -> None:
    odd = "a\r\nb\u2029c"
    item = NodeItem("n", odd)
    item.begin_edit()
    assert item.edited_text() == odd  # not the editor's "a\nb\nc"
    item.text_item.setPlainText("new")
    assert item.edited_text() == "new"


def test_editor_keys_report_to_host(app: QApplication) -> None:
    host = _Host()
    item = NodeItem("n", "Ann", host=host)
    _key(item, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
    assert host.calls == []  # not editing: keys are ignored
    item.begin_edit()
    _key(item, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
    _key(item, Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)
    _key(item, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    assert host.calls == [("commit", "n"), ("commit", "n"), ("cancel", "n")]


def test_shift_enter_inserts_newline_in_editor(app: QApplication) -> None:
    host = _Host()
    item = NodeItem("n", "", host=host)
    item.begin_edit()
    _key(item, Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier, "a")
    _key(item, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    _key(item, Qt.Key.Key_B, Qt.KeyboardModifier.NoModifier, "b")
    assert item.edited_text() == "a\nb"
    assert host.calls == []


def test_scene_commit_emits_rename_only_when_changed(view: TreeView, qtbot: QtBot) -> None:
    scene = view.tree_scene
    nid = next(iter(scene.node_items()))
    item = scene.node_item(nid)
    assert item is not None
    renames: list[tuple[str, str]] = []
    scene.rename_requested.connect(lambda i, t: renames.append((i, t)))
    scene.begin_edit(nid)
    scene.commit_edit()
    assert renames == [] and scene.editing_node_id is None
    scene.begin_edit(nid)
    item.text_item.setPlainText("\u05e9\u05e8\u05d4")
    scene.request_commit("someone-else")  # ignored: not the editing node
    assert scene.editing_node_id == nid
    scene.request_commit(nid)
    assert renames == [(nid, "\u05e9\u05e8\u05d4")]
    assert scene.editing_node_id is None
    # the scene never renames by itself: the label still shows the old name
    assert item.text_item.toPlainText() == item.label


def test_scene_cancel_and_begin_other_commits(view: TreeView) -> None:
    scene = view.tree_scene
    a, b = list(scene.node_items())[:2]
    renames: list[tuple[str, str]] = []
    scene.rename_requested.connect(lambda i, t: renames.append((i, t)))
    item_a = scene.node_item(a)
    assert item_a is not None
    scene.begin_edit(a)
    item_a.text_item.setPlainText("typed")
    scene.request_cancel(a)
    assert renames == [] and scene.editing_node_id is None
    scene.begin_edit(a)
    item_a.text_item.setPlainText("typed")
    scene.begin_edit(b)
    assert renames == [(a, "typed")]
    assert scene.editing_node_id == b


def test_button_click_survives_button_moving_before_release(view: TreeView, qtbot: QtBot) -> None:
    """Regression (M6): a relayout between press and release must not drop the click."""
    node = next(iter(view.tree_scene.node_items().values()))
    node.show_overlay()
    overlay = node.overlay
    assert overlay is not None
    fired: list[bool] = []
    overlay.add_button.clicked.connect(lambda: fired.append(True))
    p = vp_rect(view, overlay.add_button).center().toPoint()
    qtbot.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=p)
    node.setPos(node.pos() + QPointF(300, 0))  # what a relayout during the press does
    qtbot.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=p)
    assert fired == [True]
    # a release far from where the press happened still cancels
    p = vp_rect(view, overlay.add_button).center().toPoint()
    qtbot.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=p)
    node.setPos(node.pos() - QPointF(300, 0))
    qtbot.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=p + QPoint(200, 200))
    assert fired == [True]


# ------------------------------------------------------------- M9: edit-change signal
def test_editing_changed_signal_lifecycle(view: TreeView, qtbot: QtBot) -> None:
    scene = view.tree_scene
    nid = next(iter(scene.node_items()))
    item = scene.node_item(nid)
    assert item is not None
    count: list[int] = []
    scene.editing_changed.connect(lambda: count.append(1))
    scene.begin_edit(nid)
    scene.begin_edit(nid)  # again: no second connection
    assert len(count) == 1
    assert not scene.edit_has_changes()
    item.text_item.setPlainText("changed")
    assert scene.edit_has_changes()
    typed = len(count)
    assert typed >= 2
    scene.end_edit()
    assert not scene.edit_has_changes()
    after_end = len(count)
    item.text_item.setPlainText("not editing")  # no longer connected
    assert len(count) == after_end
