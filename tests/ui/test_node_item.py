"""Tests for NodeItem, EdgeItem, TreeScene and TreeView (M4), offscreen."""

from __future__ import annotations

import itertools
import math

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QKeyEvent, QMouseEvent, QPainter, QWheelEvent
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from gentree.core.layout import DEFAULT_CONFIG, box_size_for_content, clamp_size, compute
from gentree.core.model import Node, TreeModel, new_node_id
from gentree.core.schema import ViewState
from gentree.ui import theme
from gentree.ui.edge_item import EdgeItem
from gentree.ui.node_item import NodeItem
from gentree.ui.tree_scene import TreeScene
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
