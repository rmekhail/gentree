"""End-to-end UI workflow tests (offscreen)."""

from __future__ import annotations

import os
import random
import subprocess
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from gentree.controller import Controller
from gentree.core.commands import AddChildCommand, RenameCommand
from gentree.core.layout import clamp_size, compute
from gentree.core.schema import TreeDocument, ViewState
from gentree.ui.main_window import MainWindow
from gentree.ui.node_item import NodeItem, OverlayButton
from gentree.ui.tree_scene import TreeScene


def test_main_window_opens_blank(qtbot: QtBot) -> None:
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    assert window.isVisible()
    assert window.windowTitle() == "Gentree"


def test_package_entry_point_importable() -> None:
    import gentree.__main__  # noqa: F401
    from gentree.app import main

    assert callable(main)


def test_python_dash_m_gentree_runs_and_exits_cleanly() -> None:
    """Running the `gentree` package as __main__ opens the window; a timer quits it."""
    code = (
        "import sys\n"
        "from PySide6.QtCore import QTimer\n"
        "import runpy\n"
        "from gentree.app import create_app\n"
        "app = create_app(sys.argv)\n"
        "QTimer.singleShot(200, app.quit)\n"
        "runpy.run_module('gentree', run_name='__main__')\n"
    )
    src = str(Path(__file__).resolve().parents[2] / "src")
    pythonpath = os.pathsep.join(p for p in (src, os.environ.get("PYTHONPATH", "")) if p)
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": pythonpath}
    result = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, timeout=30, check=False
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")


# --------------------------------------------------------------------- M4


def build_50(controller: Controller, names: list[str]) -> list[str]:
    """Deterministic 50-node fixture built through the real pipeline."""
    rng = random.Random(50)
    ids = [controller.document.model.root_id]
    controller.push(RenameCommand(ids[0], names[0]))
    for i in range(1, 50):
        cmd = AddChildCommand(rng.choice(ids), names[i % len(names)])
        assert controller.push(cmd)
        ids.append(cmd.node_id)
    return ids


@pytest.fixture
def controller(qapp: QApplication) -> Controller:
    return Controller(TreeDocument.new(), TreeScene())


def assert_scene_matches_model(controller: Controller) -> None:
    model = controller.document.model
    scene = controller.scene
    items = scene.node_items()
    assert set(items) == set(model.iter_preorder())
    assert set(scene.edge_items()) == {n for n in model.iter_preorder() if n != model.root_id}
    sizes = {nid: item.box_size() for nid, item in items.items()}
    expected = compute(model, sizes, controller.config)
    for nid, item in items.items():
        assert (item.pos().x(), item.pos().y()) == expected[nid]
        assert item.label == model.node(nid).name
        assert clamp_size(item.box_size(), controller.config) == item.box_size()


def test_50_node_fixture_draws_without_overlaps(
    controller: Controller, unicode_names: dict[str, str]
) -> None:
    ids = build_50(controller, list(unicode_names.values()))
    assert len(ids) == 50
    assert_scene_matches_model(controller)
    rects = [
        item.box_rect().translated(item.pos()) for item in controller.scene.node_items().values()
    ]
    assert len(rects) == 50
    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            assert not rects[i].intersects(rects[j]), (i, j)
    edges = controller.scene.edge_items()
    assert len(edges) == 49
    nodes_z = {item.zValue() for item in controller.scene.node_items().values()}
    assert max(e.zValue() for e in edges.values()) < min(nodes_z)


def test_new_document_shows_single_empty_root(controller: Controller) -> None:
    items = controller.scene.node_items()
    assert list(items) == [controller.document.model.root_id]
    root = items[controller.document.model.root_id]
    assert isinstance(root, NodeItem) and root.is_root and root.label == ""
    assert controller.scene.edge_items() == {}


def test_each_command_runs_pipeline_once(controller: Controller) -> None:
    saves: list[int] = []
    controller._request_save = lambda: saves.append(1)  # type: ignore[method-assign]
    runs = controller.pipeline_runs
    root = controller.document.model.root_id
    cmd = AddChildCommand(root, "Ann")
    controller.push(cmd)
    assert controller.pipeline_runs == runs + 1 and len(saves) == 1
    controller.push(RenameCommand(cmd.node_id, "Anna"))
    assert controller.pipeline_runs == runs + 2 and len(saves) == 2
    controller.push(RenameCommand(cmd.node_id, "Anna"))  # no-op: no pipeline run
    assert controller.pipeline_runs == runs + 2 and len(saves) == 2
    controller.undo_stack.undo()
    controller.undo_stack.undo()
    assert controller.pipeline_runs == runs + 4 and len(saves) == 4
    assert_scene_matches_model(controller)
    assert controller.scene.node_item(cmd.node_id) is None


def test_rename_remeasures_and_relayouts(controller: Controller) -> None:
    root = controller.document.model.root_id
    a, b = AddChildCommand(root, "a"), AddChildCommand(root, "b")
    controller.push(a)
    controller.push(b)
    item_b = controller.scene.node_item(b.node_id)
    assert item_b is not None
    x_before = item_b.pos().x()
    controller.push(RenameCommand(a.node_id, "A very long name that widens the box"))
    assert item_b.pos().x() > x_before
    assert_scene_matches_model(controller)


def test_runtime_geometry_filled(controller: Controller) -> None:
    root = controller.document.model.root_id
    cmd = AddChildCommand(root, "x")
    controller.push(cmd)
    node = controller.document.model.node(cmd.node_id)
    item = controller.scene.node_item(cmd.node_id)
    assert item is not None
    assert (node.x, node.y) == (item.pos().x(), item.pos().y())
    assert (node.w, node.h) == item.box_size()


@pytest.mark.pipeline_errors_expected
def test_pipeline_stage_error_is_isolated(
    controller: Controller, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failing stage must not break the command: it is recorded and the model stays valid."""
    scene = controller.scene
    original = scene.sync
    calls = {"n": 0}

    def flaky_sync(*args: object, **kwargs: object) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(scene, "sync", flaky_sync)
    root = controller.document.model.root_id
    cmd = AddChildCommand(root, "kid")
    assert controller.push(cmd) is True
    assert controller.undo_stack.can_undo()
    assert isinstance(controller.last_error, RuntimeError)
    controller.document.model.check_invariants()
    # the next action brings the scene back in line
    controller.push(AddChildCommand(root, "kid2"))
    assert controller.last_error is None
    assert_scene_matches_model(controller)
    # and the failed-pipeline command can still be undone
    controller.undo_stack.undo()
    controller.undo_stack.undo()
    assert len(controller.document.model) == 1
    assert_scene_matches_model(controller)


@pytest.mark.pipeline_errors_expected
def test_layout_error_is_isolated(controller: Controller, monkeypatch: pytest.MonkeyPatch) -> None:
    from gentree.core import layout

    def broken(*args: object, **kwargs: object) -> None:
        raise ValueError("layout broke")

    monkeypatch.setattr(layout, "compute", broken)
    assert controller.push(AddChildCommand(controller.document.model.root_id, "a"))
    assert isinstance(controller.last_error, ValueError)
    assert controller.undo_stack.undo_count == 1


def test_read_only_document_rejects_commands(qapp: QApplication) -> None:
    doc = TreeDocument.new()
    doc.read_only = True
    c = Controller(doc, TreeScene())
    assert c.push(AddChildCommand(doc.model.root_id, "x")) is False
    assert len(doc.model) == 1


def test_set_document_replaces_scene_and_history(controller: Controller) -> None:
    controller.push(AddChildCommand(controller.document.model.root_id, "old"))
    old_model = controller.document.model
    new_doc = TreeDocument.new()
    controller.set_document(new_doc)
    assert controller.undo_stack.undo_count == 0
    assert list(controller.scene.node_items()) == [new_doc.model.root_id]
    runs = controller.pipeline_runs
    # the old model is disconnected
    from gentree.core.commands import UndoStack

    UndoStack(old_model).push(AddChildCommand(old_model.root_id, "ignored"))
    assert controller.pipeline_runs == runs


def test_main_window_hosts_view_with_root(qtbot: QtBot) -> None:
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    assert window.centralWidget() is window.view
    assert window.view.scene() is window.scene
    items = window.scene.node_items()
    assert len(items) == 1
    (root,) = items.values()
    assert root.is_root
    visible = window.view.mapToScene(window.view.viewport().rect()).boundingRect()
    assert visible.contains(window.scene.content_rect())


def test_main_window_fit_shortcut(qtbot: QtBot, unicode_names: dict[str, str]) -> None:
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    build_50(window.controller, list(unicode_names.values()))
    assert window.fit_action.shortcut() == QKeySequence("Ctrl+0")
    window.view.set_zoom(3.0)
    window.fit_action.trigger()
    visible = window.view.mapToScene(window.view.viewport().rect()).boundingRect()
    content = window.scene.content_rect()
    if window.view.zoom() > 0.2 + 1e-9:
        assert visible.contains(content)
    assert window.view.zoom() <= 1.0


def test_main_window_restores_loaded_view_clamped(qtbot: QtBot) -> None:
    doc = TreeDocument.new()
    doc.view = ViewState(zoom=42.0, center_x=0.0, center_y=0.0)
    window = MainWindow(doc)
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    assert window.view.zoom() == pytest.approx(3.0)
    centre = window.view.mapToScene(window.view.viewport().rect().center())
    assert centre.x() == pytest.approx(0.0, abs=2) and centre.y() == pytest.approx(0.0, abs=2)


# --------------------------------------------------------------------- M5


@pytest.fixture
def window(qtbot: QtBot) -> MainWindow:
    w = MainWindow()
    qtbot.addWidget(w)
    w.resize(900, 600)
    w.show()
    qtbot.waitExposed(w)
    w.activateWindow()
    return w


def button_vp_rect(window: MainWindow, button: OverlayButton) -> QRectF:
    view = window.view
    return button.deviceTransform(view.viewportTransform()).mapRect(button.button_rect())


def click_add_child(window: MainWindow, qtbot: QtBot, node_id: str) -> str:
    """Hover ``node_id`` with the mouse and click its + Child button; return the new id."""
    view = window.view
    item = window.scene.node_item(node_id)
    assert item is not None
    view.ensure_node_visible(node_id)
    centre = view.mapFromScene(item.box_rect().translated(item.pos()).center())
    qtbot.mouseMove(view.viewport(), QPoint(1, 1))
    qtbot.mouseMove(view.viewport(), centre)
    assert item.overlay_visible()
    overlay = item.overlay
    assert overlay is not None
    before = set(window.controller.document.model.children_of(node_id))
    qtbot.mouseClick(
        view.viewport(),
        Qt.MouseButton.LeftButton,
        pos=button_vp_rect(window, overlay.add_button).center().toPoint(),
    )
    (new_id,) = set(window.controller.document.model.children_of(node_id)) - before
    return new_id


def visible_scene_rect(window: MainWindow) -> QRectF:
    return window.view.mapToScene(window.view.viewport().rect()).boundingRect()


def test_click_add_child_adds_relayouts_and_edits(window: MainWindow, qtbot: QtBot) -> None:
    model = window.controller.document.model
    runs = window.controller.pipeline_runs
    new_id = click_add_child(window, qtbot, model.root_id)
    assert window.controller.pipeline_runs == runs + 1  # one pass through the pipeline
    assert model.parent_of(new_id) == model.root_id
    assert model.node(new_id).name == ""
    assert window.controller.undo_stack.undo_count == 1
    assert_scene_matches_model(window.controller)
    new_item = window.scene.node_item(new_id)
    assert new_item is not None
    # the new node is selected and in edit mode
    assert window.scene.selected_node_id() == new_id
    assert window.scene.editing_node_id == new_id
    assert new_item.is_editing
    flags = new_item.text_item.textInteractionFlags()
    assert flags == Qt.TextInteractionFlag.TextEditorInteraction
    assert window.scene.focusItem() is new_item.text_item
    model.check_invariants()


def test_add_child_animates_existing_nodes_to_final_positions(
    window: MainWindow, qtbot: QtBot
) -> None:
    c = window.controller
    model = c.document.model
    root = model.root_id
    a, b = AddChildCommand(root, "a"), AddChildCommand(root, "b")
    c.push(a)
    c.push(b)
    a1 = AddChildCommand(a.node_id, "a1")
    c.push(a1)
    assert not window.scene.is_animating()  # programmatic pushes do not animate
    item_b = window.scene.node_item(b.node_id)
    assert item_b is not None
    old_b = QPointF(item_b.pos())
    click_add_child(window, qtbot, a.node_id)
    # positions are final right away; only the drawing is animated
    assert window.scene.is_animating()
    assert item_b.pos() != old_b
    node_b = model.node(b.node_id)
    assert (item_b.pos().x(), item_b.pos().y()) == (node_b.x, node_b.y)
    assert item_b.visual_offset() != (0.0, 0.0)
    assert_scene_matches_model(c)
    qtbot.waitUntil(lambda: not window.scene.is_animating(), timeout=2000)
    for nid, item in window.scene.node_items().items():
        node = model.node(nid)
        assert item.transform().isIdentity()
        assert item.sceneBoundingRect().topLeft() - item.boundingRect().topLeft() == QPointF(
            node.x, node.y
        )
    for edge in window.scene.edge_items().values():
        assert edge.drawn_points == edge.points
    assert_scene_matches_model(c)


def test_animation_can_be_disabled(window: MainWindow, qtbot: QtBot) -> None:
    window.scene.animations_enabled = False
    root = window.controller.document.model.root_id
    a = AddChildCommand(root, "a")
    window.controller.push(a)
    window.controller.push(AddChildCommand(root, "b"))
    window.controller.push(AddChildCommand(a.node_id, "a1"))
    click_add_child(window, qtbot, a.node_id)
    assert not window.scene.is_animating()


def test_add_child_auto_scrolls_to_new_node(window: MainWindow, qtbot: QtBot) -> None:
    c = window.controller
    root = c.document.model.root_id
    leaves = []
    for i in range(12):
        cmd = AddChildCommand(root, f"person {i}")
        c.push(cmd)
        leaves.append(cmd.node_id)
    view = window.view
    view.set_zoom(2.0)
    first = window.scene.node_item(leaves[0])
    assert first is not None
    view.centerOn(first.box_rect().translated(first.pos()).center())
    last = leaves[-1]
    # precondition: the place where the new child will appear is off screen
    last_item = window.scene.node_item(last)
    assert last_item is not None
    assert not visible_scene_rect(window).intersects(
        last_item.box_rect().translated(last_item.pos())
    )
    new_id = window.add_child(last)
    assert new_id is not None
    new_item = window.scene.node_item(new_id)
    assert new_item is not None
    assert visible_scene_rect(window).contains(new_item.box_rect().translated(new_item.pos()))
    assert view.zoom() == pytest.approx(2.0)  # scrolls, never zooms


def test_tab_adds_child_to_selected_node(window: MainWindow, qtbot: QtBot) -> None:
    model = window.controller.document.model
    view = window.view
    root_item = window.scene.node_item(model.root_id)
    assert root_item is not None
    # click the root to select it, then Tab
    qtbot.mouseClick(
        view.viewport(),
        Qt.MouseButton.LeftButton,
        pos=view.mapFromScene(root_item.box_rect().translated(root_item.pos()).center()),
    )
    assert window.scene.selected_node_id() == model.root_id
    view.setFocus()
    qtbot.keyClick(view, Qt.Key.Key_Tab)
    (child,) = model.children_of(model.root_id)
    assert window.scene.selected_node_id() == child
    assert window.scene.editing_node_id == child
    # Tab again (focus is in the editor now): adds a grandchild to the new selection
    qtbot.keyClick(view, Qt.Key.Key_Tab)
    (grandchild,) = model.children_of(child)
    assert window.scene.editing_node_id == grandchild
    old_item = window.scene.node_item(child)
    assert old_item is not None and not old_item.is_editing
    assert old_item.text_item.toPlainText() == ""
    assert_scene_matches_model(window.controller)


def test_tab_without_selection_does_nothing(window: MainWindow, qtbot: QtBot) -> None:
    window.scene.clearSelection()
    window.view.setFocus()
    qtbot.keyClick(window.view, Qt.Key.Key_Tab)
    assert len(window.controller.document.model) == 1
    assert window.controller.undo_stack.undo_count == 0


def test_edit_button_enters_edit_mode_without_mutation(window: MainWindow, qtbot: QtBot) -> None:
    c = window.controller
    cmd = AddChildCommand(c.document.model.root_id, "Ann")
    c.push(cmd)
    view = window.view
    item = window.scene.node_item(cmd.node_id)
    assert item is not None
    qtbot.mouseMove(view.viewport(), QPoint(1, 1))
    centre = view.mapFromScene(item.box_rect().translated(item.pos()).center())
    qtbot.mouseMove(view.viewport(), centre)
    overlay = item.overlay
    assert overlay is not None
    runs = c.pipeline_runs
    qtbot.mouseClick(
        view.viewport(),
        Qt.MouseButton.LeftButton,
        pos=button_vp_rect(window, overlay.edit_button).center().toPoint(),
    )
    assert item.is_editing and window.scene.editing_node_id == cmd.node_id
    assert window.scene.selected_node_id() == cmd.node_id
    assert c.pipeline_runs == runs and c.undo_stack.undo_count == 1


def test_read_only_document_refuses_add_child(qtbot: QtBot) -> None:
    doc = TreeDocument.new()
    doc.read_only = True
    w = MainWindow(doc)
    qtbot.addWidget(w)
    w.show()
    qtbot.waitExposed(w)
    root = doc.model.root_id
    assert w.add_child(root) is None
    w.scene.select_node(root)
    w.add_child_to_selection()
    w.edit_node(root)
    assert len(doc.model) == 1
    assert w.scene.editing_node_id is None
    assert not w.scene.is_animating()


def test_undo_after_ui_add_child_drops_editing_item(window: MainWindow, qtbot: QtBot) -> None:
    new_id = window.add_child(window.controller.document.model.root_id)
    assert new_id is not None and window.scene.editing_node_id == new_id
    assert window.controller.undo_stack.undo()
    assert window.scene.node_item(new_id) is None
    assert window.scene.editing_node_id is None
    assert_scene_matches_model(window.controller)


def test_many_ui_adds_end_consistent(window: MainWindow, qtbot: QtBot) -> None:
    rng = random.Random(5)
    model = window.controller.document.model
    ids = [model.root_id]
    for _ in range(25):
        new_id = window.add_child(rng.choice(ids))
        assert new_id is not None
        ids.append(new_id)
    qtbot.waitUntil(lambda: not window.scene.is_animating(), timeout=2000)
    assert_scene_matches_model(window.controller)
    for item in window.scene.node_items().values():
        assert item.transform().isIdentity()
