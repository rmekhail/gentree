"""Independent M4 verification tests (tester). Static rendering, offscreen."""

from __future__ import annotations

import ast
import itertools
import json
import logging
import math
import random
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QAction, QKeyEvent, QKeySequence, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication, QGraphicsItem, QGraphicsTextItem
from pytestqt.qtbot import QtBot

from gentree.controller import Controller
from gentree.core import layout
from gentree.core.commands import AddChildCommand, RenameCommand
from gentree.core.layout import DEFAULT_CONFIG, compute
from gentree.core.model import Node
from gentree.core.schema import TreeDocument, ViewState, dump_document
from gentree.ui.main_window import MainWindow
from gentree.ui.node_item import NodeItem
from gentree.ui.tree_scene import TreeScene
from gentree.ui.tree_view import TreeView

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "gentree"
FIXTURE = ROOT / "tests" / "fixtures" / "unicode_names.json"
TOL = 0.51

EXTRA_NAMES = [
    "\u0645\u062d\u0645\u062f \u0628\u0646 \u0639\u0628\u062f \u0627\u0644\u0644\u0647",
    "\u05d0\u05d1\u05e8\u05d4\u05dd",
    "Anna \u05d0\u05e0\u05d4 \u0622\u0646\u0627 123",
    "e\u0301",
    "\u00e9",
    "\U0001f468\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466",
    "line1\nline2\nline3",
    "x" * 400,  # unbroken
    "\u5f20" * 300,
    "\u0645" * 2000,
    "\u0915\u094d\u0937\u0924\u094d\u0930\u093f\u092f " * 40,
    "",
]


def all_names() -> list[str]:
    base = list(json.loads(FIXTURE.read_text(encoding="utf-8")).values())
    return base + EXTRA_NAMES


def scene_box(item: NodeItem) -> QRectF:
    return item.box_rect().translated(item.pos())


def build_tree(controller: Controller, n: int, names: list[str], seed: int = 4) -> list[str]:
    rng = random.Random(seed)
    model = controller.document.model
    ids = [model.root_id]
    assert controller.push(RenameCommand(ids[0], names[0]))
    for i in range(1, n):
        cmd = AddChildCommand(rng.choice(ids), names[i % len(names)])
        assert controller.push(cmd)
        ids.append(cmd.node_id)
    return ids


@pytest.fixture
def controller(qapp: QApplication) -> Controller:
    return Controller(TreeDocument.new(), TreeScene())


@pytest.fixture
def window(qtbot: QtBot) -> MainWindow:
    w = MainWindow()
    qtbot.addWidget(w)
    w.resize(900, 600)
    w.show()
    qtbot.waitExposed(w)
    return w


# ------------------------------------------------------- 50-node rendering
def test_50_nodes_unicode_no_overlap_text_inside_boxes(controller: Controller) -> None:
    names = all_names()
    build_tree(controller, 50, names)
    scene = controller.scene
    model = controller.document.model
    items = scene.node_items()
    assert len(items) == 50 and len(scene.edge_items()) == 49
    boxes = {nid: scene_box(it) for nid, it in items.items()}
    # no overlap of boxes nor of full bounding rects (incl. border pen)
    bounds = {nid: it.sceneBoundingRect() for nid, it in items.items()}
    keys = list(items)
    for i, a in enumerate(keys):
        for b in keys[i + 1 :]:
            assert not boxes[a].intersects(boxes[b])
            assert not bounds[a].intersects(bounds[b])
    for nid, it in items.items():
        box = boxes[nid]
        assert box.width() <= DEFAULT_CONFIG.max_box_w + 1e-9
        assert box.width() >= DEFAULT_CONFIG.min_box_w and box.height() >= 56
        text = it.text_item.sceneBoundingRect()
        assert text.left() >= box.left() + DEFAULT_CONFIG.padding - TOL, model.node(nid).name[:20]
        assert text.right() <= box.right() - DEFAULT_CONFIG.padding + TOL
        assert text.top() >= box.top() - TOL and text.bottom() <= box.bottom() + TOL
        # The laid-out text lines must also fit horizontally (not just the item rect).
        doc = it.text_item.document()
        lay = doc.documentLayout()
        block = doc.begin()
        while block.isValid():
            line_layout = block.layout()
            for li in range(line_layout.lineCount()):
                line = line_layout.lineAt(li)
                assert line.naturalTextWidth() <= doc.textWidth() + TOL
            block = block.next()
        assert lay.documentSize().width() <= box.width() - 2 * DEFAULT_CONFIG.padding + TOL


def test_drawn_geometry_equals_layout_input(controller: Controller) -> None:
    build_tree(controller, 50, all_names(), seed=9)
    model = controller.document.model
    items = controller.scene.node_items()
    sizes = {nid: it.box_size() for nid, it in items.items()}
    positions = compute(model, sizes, controller.config)
    for nid, it in items.items():
        node = model.node(nid)
        assert (it.pos().x(), it.pos().y()) == positions[nid] == (node.x, node.y)
        assert (it.box_rect().width(), it.box_rect().height()) == sizes[nid] == (node.w, node.h)


def test_edges_orthogonal_elbows_bottom_to_top_below_nodes_not_crossing(
    controller: Controller,
) -> None:
    build_tree(controller, 50, all_names(), seed=11)
    scene = controller.scene
    model = controller.document.model
    items = scene.node_items()
    boxes = {nid: scene_box(it) for nid, it in items.items()}
    node_z = min(it.zValue() for it in items.values())
    for cid, edge in scene.edge_items().items():
        assert edge.zValue() < node_z
        pid = model.parent_of(cid)
        assert pid is not None
        path = edge.path()
        pts = [path.elementAt(i) for i in range(path.elementCount())]
        pts_xy = [(p.x, p.y) for p in pts]
        p_box, c_box = boxes[pid], boxes[cid]
        assert pts_xy[0] == pytest.approx((p_box.center().x(), p_box.bottom()))
        assert pts_xy[-1] == pytest.approx((c_box.center().x(), c_box.top()))
        for (x1, y1), (x2, y2) in itertools.pairwise(pts_xy):
            assert x1 == pytest.approx(x2) or y1 == pytest.approx(y2)
            seg = QRectF(QPointF(min(x1, x2), min(y1, y2)), QPointF(max(x1, x2), max(y1, y2)))
            for nid, box in boxes.items():
                inner = box.adjusted(0.5, 0.5, -0.5, -0.5)
                if seg.width() == 0 or seg.height() == 0:
                    # degenerate rect; test via sample points
                    for t in (0.0, 0.25, 0.5, 0.75, 1.0):
                        pt = QPointF(x1 + (x2 - x1) * t, y1 + (y2 - y1) * t)
                        assert not inner.contains(pt), (cid, nid)


# ------------------------------------------------------------ Unicode / RTL
def _directions(item: NodeItem) -> list[Qt.LayoutDirection]:
    doc = item.text_item.document()
    out = []
    block = doc.begin()
    while block.isValid():
        out.append(block.textDirection())
        block = block.next()
    return out


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("\u0645\u062d\u0645\u062f", [Qt.LayoutDirection.RightToLeft]),
        ("\u05d9\u05e2\u05e7\u05d1", [Qt.LayoutDirection.RightToLeft]),
        ("John", [Qt.LayoutDirection.LeftToRight]),
        ("123 \u05d0\u05d1", [Qt.LayoutDirection.RightToLeft]),
        (
            "Anna\n\u0622\u0646\u0627\n\u5f20\u4f1f",
            [
                Qt.LayoutDirection.LeftToRight,
                Qt.LayoutDirection.RightToLeft,
                Qt.LayoutDirection.LeftToRight,
            ],
        ),
    ],
)
def test_auto_direction_per_paragraph(qapp: QApplication, name: str, expected: list) -> None:
    item = NodeItem("id", name)
    assert _directions(item) == expected


@pytest.mark.parametrize("name", all_names())
def test_label_text_verbatim_and_within_max_width(qapp: QApplication, name: str) -> None:
    item = NodeItem("id", name)
    shown = item.text_item.toPlainText()
    if "\r" not in name and "\u2028" not in name:
        assert shown == name
    w, h = item.box_size()
    assert DEFAULT_CONFIG.min_box_w <= w <= DEFAULT_CONFIG.max_box_w
    assert h >= DEFAULT_CONFIG.min_box_h
    text = item.text_item.boundingRect().translated(item.text_item.pos())
    assert text.right() <= w - DEFAULT_CONFIG.padding + TOL
    assert text.bottom() <= h + TOL


def test_combining_vs_precomposed_distinct(qapp: QApplication) -> None:
    a, b = NodeItem("a", "e\u0301"), NodeItem("b", "\u00e9")
    assert a.text_item.toPlainText() == "e\u0301"
    assert b.text_item.toPlainText() == "\u00e9"


def test_text_not_editable_or_interactive_by_default(qapp: QApplication) -> None:
    # M5 made boxes hoverable (lazy overlay); a fresh, unhovered box still carries
    # only its read-only label, so static rendering is unchanged.
    item = NodeItem("id", "x")
    assert item.text_item.textInteractionFlags() == Qt.TextInteractionFlag.NoTextInteraction
    assert item.childItems() == [item.text_item]
    assert isinstance(item.text_item, QGraphicsTextItem)
    assert not (item.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsMovable)


def test_root_accent_border_and_corner_radius(controller: Controller) -> None:
    from gentree.ui import theme

    build_tree(controller, 5, ["a"])
    items = controller.scene.node_items()
    root = items[controller.document.model.root_id]
    others = [it for nid, it in items.items() if it is not root]
    assert root.is_root and not any(it.is_root for it in others)
    rp, op = root.border_pen(), others[0].border_pen()
    assert rp.color() != op.color()
    assert rp.widthF() > op.widthF()
    assert theme.NODE_CORNER_RADIUS == 8.0


# ---------------------------------------------------------- pipeline
def test_pipeline_order_and_single_run_per_action(
    controller: Controller, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    scene = controller.scene
    orig_measure, orig_sync, orig_compute = scene.measure, scene.sync, layout.compute

    def measure(model):  # type: ignore[no-untyped-def]
        calls.append("measure")
        return orig_measure(model)

    def comp(*a, **k):  # type: ignore[no-untyped-def]
        calls.append("layout")
        return orig_compute(*a, **k)

    def sync(model, pos):  # type: ignore[no-untyped-def]
        calls.append("sync")
        return orig_sync(model, pos)

    monkeypatch.setattr(scene, "measure", measure)
    monkeypatch.setattr(scene, "sync", sync)
    monkeypatch.setattr(layout, "compute", comp)
    monkeypatch.setattr(controller, "_request_save", lambda: calls.append("save"))
    model = controller.document.model
    cmd = AddChildCommand(model.root_id, "a")
    assert controller.push(cmd)
    assert calls == ["measure", "layout", "sync", "save"]
    calls.clear()
    assert controller.push(RenameCommand(cmd.node_id, "\u05d0"))
    assert calls == ["measure", "layout", "sync", "save"]
    calls.clear()
    assert controller.undo_stack.undo()
    assert calls == ["measure", "layout", "sync", "save"]
    calls.clear()
    assert controller.undo_stack.redo()
    assert calls == ["measure", "layout", "sync", "save"]
    calls.clear()
    # no-op rename: nothing runs
    assert not controller.push(RenameCommand(cmd.node_id, "\u05d0"))
    assert calls == []
    assert controller.last_error is None


def test_single_subscriber_and_set_document_detaches(qapp: QApplication) -> None:
    doc1, doc2 = TreeDocument.new(), TreeDocument.new()
    c = Controller(doc1, TreeScene())
    assert len(doc1.model.changed) == 1
    c.set_document(doc2)
    assert len(doc1.model.changed) == 0
    assert len(doc2.model.changed) == 1
    runs = c.pipeline_runs
    # mutating the old document must not redraw
    from gentree.core.commands import UndoStack

    UndoStack(doc1.model).push(AddChildCommand(doc1.model.root_id, "x"))
    assert c.pipeline_runs == runs
    assert set(c.scene.node_items()) == {doc2.model.root_id}


def test_pipeline_calls_only_in_controller() -> None:
    offenders = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                name = node.func.attr
                pipeline = {"sync", "measure", "_request_save", "request_save", "compute"}
                if name in pipeline and path.name != "controller.py":
                    offenders.append(f"{path.name}:{node.lineno}:{name}")
    assert offenders == []


@pytest.mark.pipeline_errors_expected
def test_stage_error_isolated_but_visible(
    controller: Controller, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    model = controller.document.model

    def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("sync broke")

    monkeypatch.setattr(controller.scene, "sync", broken)
    with caplog.at_level(logging.ERROR, logger="gentree.controller"):
        cmd = AddChildCommand(model.root_id, "a")
        assert controller.push(cmd)
    assert isinstance(controller.last_error, RuntimeError)
    assert any("pipeline stage failed" in r.getMessage() for r in caplog.records)
    assert cmd.node_id in model  # command recorded and model valid
    model.check_invariants()
    monkeypatch.undo()
    assert controller.undo_stack.undo()
    assert controller.last_error is None
    assert set(controller.scene.node_items()) == {model.root_id}


def test_runtime_geometry_not_persisted_nor_in_equality(controller: Controller) -> None:
    ids = build_tree(controller, 6, ["a", "\u05d0"])
    model = controller.document.model
    n = model.node(ids[3])
    assert (n.w, n.h) != (0.0, 0.0)
    plain = Node(id=n.id, name=n.name, parent_id=n.parent_id, children=list(n.children))
    assert plain == n
    raw = dump_document(controller.document)
    for e in raw["nodes"]:
        assert set(e) == {"id", "name", "parent_id", "order"}


# ------------------------------------------------------------- view
def _wheel(view: TreeView, delta: int, mods: Qt.KeyboardModifier) -> None:
    pos = QPointF(view.viewport().rect().center())
    ev = QWheelEvent(
        pos,
        QPointF(view.viewport().mapToGlobal(pos.toPoint())),
        QPoint(0, 0),
        QPoint(0, delta),
        Qt.MouseButton.NoButton,
        mods,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(view.viewport(), ev)


def _mouse(view: TreeView, kind: QEvent.Type, pos: QPoint, button: Qt.MouseButton) -> None:
    held = Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else button
    ev = QMouseEvent(
        kind,
        QPointF(pos),
        QPointF(view.viewport().mapToGlobal(pos)),
        button if kind != QEvent.Type.MouseMove else Qt.MouseButton.NoButton,
        held,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(view.viewport(), ev)


def test_ctrl_wheel_zoom_clamped_both_ends(window: MainWindow) -> None:
    v = window.view
    for _ in range(60):
        _wheel(v, 120, Qt.KeyboardModifier.ControlModifier)
    assert v.zoom() == pytest.approx(3.0)
    for _ in range(120):
        _wheel(v, -120, Qt.KeyboardModifier.ControlModifier)
    assert v.zoom() == pytest.approx(0.2)
    # small trackpad deltas never escape the range either
    for _ in range(500):
        _wheel(v, -7, Qt.KeyboardModifier.ControlModifier)
    assert v.zoom() == pytest.approx(0.2)
    z = v.zoom()
    _wheel(v, 120, Qt.KeyboardModifier.NoModifier)
    _wheel(v, 120, Qt.KeyboardModifier.ShiftModifier)
    assert v.zoom() == z


def test_pan_middle_and_space_drag_do_not_touch_model(window: MainWindow) -> None:
    ids = build_tree(window.controller, 30, ["wide name " * 3])
    v = window.view
    v.set_zoom(2.0)
    before = [(n.id, n.name, list(n.children)) for n in window.controller.document.model.nodes()]
    h, vb = v.horizontalScrollBar(), v.verticalScrollBar()
    h.setValue((h.minimum() + h.maximum()) // 2)
    vb.setValue((vb.minimum() + vb.maximum()) // 2)
    start = (h.value(), vb.value())
    p = QPoint(200, 200)
    _mouse(v, QEvent.Type.MouseButtonPress, p, Qt.MouseButton.MiddleButton)
    _mouse(v, QEvent.Type.MouseMove, p + QPoint(30, 20), Qt.MouseButton.MiddleButton)
    _mouse(v, QEvent.Type.MouseButtonRelease, p + QPoint(30, 20), Qt.MouseButton.MiddleButton)
    assert (h.value(), vb.value()) == (start[0] - 30, start[1] - 20)
    v.setFocus()
    QApplication.sendEvent(
        v, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
    )
    start = (h.value(), vb.value())
    _mouse(v, QEvent.Type.MouseButtonPress, p, Qt.MouseButton.LeftButton)
    _mouse(v, QEvent.Type.MouseMove, p + QPoint(-15, -10), Qt.MouseButton.LeftButton)
    _mouse(v, QEvent.Type.MouseButtonRelease, p + QPoint(-15, -10), Qt.MouseButton.LeftButton)
    assert (h.value(), vb.value()) == (start[0] + 15, start[1] + 10)
    QApplication.sendEvent(
        v, QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier)
    )
    after = [(n.id, n.name, list(n.children)) for n in window.controller.document.model.nodes()]
    assert after == before and len(ids) == 30


def test_fit_ctrl_0_shows_every_node(window: MainWindow, qtbot: QtBot) -> None:
    build_tree(window.controller, 50, all_names())
    v = window.view
    v.set_zoom(3.0)
    assert window.fit_action.shortcut() == QKeySequence("Ctrl+0")
    window.activateWindow()
    v.setFocus()
    qtbot.keyClick(v, Qt.Key.Key_0, Qt.KeyboardModifier.ControlModifier)
    if v.zoom() == pytest.approx(3.0):  # shortcut delivery can be flaky offscreen
        window.fit_action.trigger()
    assert 0.2 <= v.zoom() <= 1.0
    visible = v.mapToScene(v.viewport().rect()).boundingRect()
    if v.zoom() > 0.2 + 1e-9:
        for it in window.scene.node_items().values():
            assert visible.contains(scene_box(it)), it.label[:10]


def test_shortcut_ctrl_0_triggers_fit(window: MainWindow, qtbot: QtBot) -> None:
    fired: list[bool] = []
    window.fit_action.triggered.connect(lambda *_: fired.append(True))
    window.activateWindow()
    window.view.setFocus()
    qtbot.keyClick(window.view, Qt.Key.Key_0, Qt.KeyboardModifier.ControlModifier)
    assert fired, "Ctrl+0 did not trigger Fit"


@pytest.mark.parametrize(
    ("zoom", "expected"),
    [
        (10.0, 3.0),
        (0.01, 0.2),
        (math.nan, 1.0),
        (-1.0, 1.0),
        (0.0, 1.0),
        (math.inf, 1.0),
        (1.7, 1.7),
    ],
)
def test_loaded_view_zoom_clamped(qtbot: QtBot, zoom: float, expected: float) -> None:
    doc = TreeDocument.new()
    doc.view = ViewState(zoom=zoom, center_x=0.0, center_y=0.0)
    w = MainWindow(doc)
    qtbot.addWidget(w)
    assert w.view.zoom() == pytest.approx(expected)


# --------------------------------------------------------- scope (no M8+)
def test_no_m8_plus_features(window: MainWindow) -> None:
    """M7 added autosave (worker thread and file I/O in core/persistence.py, the
    untitled path via QStandardPaths in app.py). File management (M8) and
    undo/redo UI, animation toggle (M9) must still be absent."""
    model = window.controller.document.model
    assert len(model) == 1
    assert not window.controller.undo_stack.can_undo()
    for it in window.scene.items():
        assert not (it.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsMovable)
    banned = {
        "QUndoStack",
        "QFileDialog",
        "QMessageBox",
        "QSettings",
        "QLockFile",
        "QKeySequence.StandardKey.Undo",
        "QKeySequence.StandardKey.Redo",
        "QKeySequence.StandardKey.Open",
        "QKeySequence.StandardKey.Save",
        "QKeySequence.StandardKey.SaveAs",
        "QKeySequence.StandardKey.New",
        "Ctrl+Z",
        "Ctrl+Y",
        "Ctrl+O",
        "Ctrl+S",
        "Ctrl+N",
        "Save As",
        "Save &As",
        "&Open",
        "recent_file",
        "recent file",
        "Recent File",
        "RecentFile",
        ".lock",
    }
    for path in SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for word in banned:
            assert word not in text, f"{word} in {path.name}"
    # Threads and file I/O are confined to core/persistence.py (the autosave service).
    for path in [*(SRC / "ui").glob("*.py"), SRC / "controller.py", SRC / "app.py"]:
        text = path.read_text(encoding="utf-8")
        for word in ("QThread", "QRunnable", "threading", "concurrent.futures", "QSaveFile"):
            assert word not in text, f"{word} in {path.name}"
    for path in SRC.rglob("*.py"):
        if path.name == "persistence.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
                where = f"{path.name}:{node.lineno} {name}"
                assert name not in {"open", "write_bytes", "write_text", "fsync"}, where
                if name == "replace":
                    assert _is_str_replace(fn), where
    # No animation toggle yet (M9): nothing outside TreeScene sets animations_enabled.
    for path in SRC.rglob("*.py"):
        if path.name == "tree_scene.py":
            continue
        assert "animations_enabled" not in path.read_text(encoding="utf-8"), path.name
    # No File/Edit menus or file/undo actions yet (M8/M9).
    menus = [a.text().replace("&", "") for a in window.menuBar().actions()]
    assert "File" not in menus and "Edit" not in menus
    shortcuts = {a.shortcut().toString() for a in window.findChildren(QAction)}
    assert not shortcuts & {"Ctrl+Z", "Ctrl+Y", "Ctrl+Shift+Z", "Ctrl+S", "Ctrl+O", "Ctrl+N"}
    labels = {a.text().replace("&", "").lower() for a in window.findChildren(QAction)}
    for word in ("open", "save as", "new", "undo", "redo", "recent", "animat"):
        assert not any(word in label for label in labels), word


def _is_str_replace(fn: ast.expr) -> bool:
    """``x.replace(a, b)`` on strings is fine; ``os.replace`` is file I/O."""
    return not (
        isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) and fn.value.id == "os"
    )


def test_fonts_and_colors_only_in_theme() -> None:
    banned_calls = {"QColor", "QFont", "QFontDatabase"}
    for path in SRC.rglob("*.py"):
        if path.name == "theme.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "")
                assert name not in banned_calls, f"{path.name}:{node.lineno}"
                if name in {"QPen", "QBrush"}:
                    assert node.args, f"{path.name}:{node.lineno} default pen/brush"
            if isinstance(node, ast.Attribute) and node.attr == "GlobalColor":
                pytest.fail(f"{path.name}:{node.lineno} uses Qt.GlobalColor")
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                s = node.value.strip()
                assert not (s.startswith("#") and len(s) in (4, 7, 9)), f"{path.name} hex colour"
