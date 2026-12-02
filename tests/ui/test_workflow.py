"""End-to-end UI workflow tests (offscreen)."""

from __future__ import annotations

import os
import random
import statistics
import subprocess
import sys
import time
from collections.abc import Iterator
from functools import partial
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QLockFile, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QAction, QFocusEvent, QKeyEvent, QKeySequence, QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget
from pytestqt.qtbot import QtBot

from gentree.app import load_untitled
from gentree.controller import Controller
from gentree.core.codec import BsonCodec
from gentree.core.commands import AddChildCommand, RenameCommand, UndoStack
from gentree.core.layout import clamp_size, compute
from gentree.core.model import Node, TreeModel, new_node_id
from gentree.core.persistence import (
    AutosaveService,
    Preferences,
    RecentFiles,
    SaveEvent,
    SaveState,
    backup_path,
    read_document,
)
from gentree.core.schema import FileDict, TreeDocument, ViewState, dump_document, load_document
from gentree.ui import main_window as main_window_module
from gentree.ui.main_window import READ_ONLY_LOCKED, READ_ONLY_NEWER, FileDialogs, MainWindow
from gentree.ui.node_item import NodeItem, OverlayButton
from gentree.ui.tree_scene import TreeScene
from gentree.ui.tree_view import TreeView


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


def test_python_dash_m_gentree_runs_and_exits_cleanly(tmp_path: Path) -> None:
    """Running the `gentree` package as __main__ opens the window; a timer quits it.

    Hermetic: GENTREE_DATA_DIR points the untitled autosave location into tmp_path.
    """
    code = (
        "import sys\n"
        "from PySide6.QtCore import QTimer\n"
        "import runpy\n"
        "from gentree.app import create_app, untitled_path\n"
        "app = create_app(sys.argv)\n"
        "print('UNTITLED', untitled_path(), flush=True)\n"
        "QTimer.singleShot(200, app.quit)\n"
        "runpy.run_module('gentree', run_name='__main__')\n"
    )
    src = str(Path(__file__).resolve().parents[2] / "src")
    pythonpath = os.pathsep.join(p for p in (src, os.environ.get("PYTHONPATH", "")) if p)
    data = tmp_path / "data"
    env = {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONPATH": pythonpath,
        "GENTREE_DATA_DIR": str(data),
    }
    result = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, timeout=30, check=False
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    (line,) = [ln for ln in result.stdout.decode().splitlines() if ln.startswith("UNTITLED ")]
    resolved = Path(line.removeprefix("UNTITLED "))
    assert resolved == data / "untitled.gtree"
    assert resolved.is_relative_to(tmp_path)
    # opening and quitting performs no action, so nothing is written anywhere
    assert not data.exists() or list(data.iterdir()) == []


def test_data_dir_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from PySide6.QtCore import QStandardPaths

    from gentree.app import DATA_DIR_ENV, data_dir, untitled_path

    monkeypatch.setenv(DATA_DIR_ENV, str(tmp_path))
    assert data_dir() == tmp_path
    assert untitled_path() == tmp_path / "untitled.gtree"
    monkeypatch.delenv(DATA_DIR_ENV)
    base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
    assert untitled_path() == Path(base) / "untitled.gtree"


def test_test_session_never_uses_real_app_data() -> None:
    from gentree.app import untitled_path

    real_home = Path.home()
    path = untitled_path()
    assert "gentree-test-data-" in str(path)
    assert not path.is_relative_to(real_home / "Library") and ".local/share" not in str(path)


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


# --------------------------------------------------------------------- M6


def type_text(window: MainWindow, text: str) -> None:
    """Type ``text`` into the focused editor (QTest.keyClicks only handles ASCII)."""
    QApplication.sendEvent(
        window.view, QKeyEvent(QEvent.Type.KeyPress, 0, Qt.KeyboardModifier.NoModifier, text)
    )


def press(
    window: MainWindow,
    key: Qt.Key,
    mods: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> None:
    QApplication.sendEvent(window.view, QKeyEvent(QEvent.Type.KeyPress, key, mods))
    QApplication.sendEvent(window.view, QKeyEvent(QEvent.Type.KeyRelease, key, mods))


def item(window: MainWindow, nid: str) -> NodeItem:
    it = window.scene.node_item(nid)
    assert it is not None
    return it


def viewport_point(window: MainWindow, nid: str) -> QPoint:
    it = item(window, nid)
    return window.view.mapFromScene(it.box_rect().translated(it.pos()).center())


def assert_no_overlaps(window: MainWindow) -> None:
    boxes = [it.box_rect().translated(it.pos()) for it in window.scene.node_items().values()]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1 :]:
            inter = a.intersected(b)
            assert inter.width() <= 1e-9 or inter.height() <= 1e-9


def committed_window(window: MainWindow) -> tuple[Controller, str]:
    """The window's root committed as 'Root' (leaves nothing in edit mode)."""
    root = window.controller.document.model.root_id
    assert window.scene.editing_node_id == root
    type_text(window, "Root")
    press(window, Qt.Key.Key_Return)
    assert window.scene.editing_node_id is None
    return window.controller, root


def test_new_document_root_starts_in_edit_mode(window: MainWindow) -> None:
    model = window.controller.document.model
    root = model.root_id
    assert window.scene.editing_node_id == root
    assert window.scene.selected_node_id() == root
    assert item(window, root).is_editing
    assert window.scene.focusItem() is item(window, root).text_item
    assert window.controller.undo_stack.undo_count == 0


def test_loaded_document_does_not_start_editing(qtbot: QtBot) -> None:
    w = MainWindow(TreeDocument.new())
    qtbot.addWidget(w)
    assert w.scene.editing_node_id is None


def test_type_and_enter_commits_through_pipeline(window: MainWindow) -> None:
    c = window.controller
    root = c.document.model.root_id
    runs = c.pipeline_runs
    type_text(window, "Abraham")
    assert c.document.model.node(root).name == ""  # nothing committed while typing
    press(window, Qt.Key.Key_Return)
    assert c.document.model.node(root).name == "Abraham"
    assert c.pipeline_runs == runs + 1
    assert c.undo_stack.undo_count == 1 and c.undo_stack.undo_text == "Rename"
    assert window.scene.editing_node_id is None
    assert not item(window, root).is_editing
    assert item(window, root).label == "Abraham"
    assert window.scene.selected_node_id() == root  # stays selected
    assert_scene_matches_model(c)


def test_keypad_enter_commits(window: MainWindow) -> None:
    root = window.controller.document.model.root_id
    type_text(window, "K")
    press(window, Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)
    assert window.controller.document.model.node(root).name == "K"


@pytest.mark.parametrize(
    "name",
    [
        "\u0645\u062d\u0645\u062f \u0628\u0646 \u0639\u0628\u062f \u0627\u0644\u0644\u0647",
        "\u05d0\u05d1\u05e8\u05d4\u05dd",
        "\u5f20\u4f1f\u6587",
        "\u0418\u0432\u0430\u043d",
        "\u0915\u094d\u0937\u0924\u094d\u0930\u093f\u092f",
        "e\u0301 a\u0308",
        "\U0001f468\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466",
        "Anna\u00a0Maria",  # no-break space kept verbatim
        "  padded  ",  # no trimming
    ],
)
def test_unicode_typed_name_committed_verbatim(window: MainWindow, name: str) -> None:
    c = window.controller
    root = c.document.model.root_id
    type_text(window, name)
    press(window, Qt.Key.Key_Return)
    assert c.document.model.node(root).name == name
    assert item(window, root).label == name
    assert item(window, root).box_size() == NodeItem("x", name).box_size()  # re-measured
    assert_scene_matches_model(c)


def test_shift_enter_inserts_newline(window: MainWindow) -> None:
    c = window.controller
    root = c.document.model.root_id
    one_line_h = item(window, root).box_size()[1]
    type_text(window, "Mary")
    press(window, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    assert window.scene.editing_node_id == root  # still editing
    type_text(window, "\u05de\u05e8\u05d9\u05dd")
    press(window, Qt.Key.Key_Return)
    assert c.document.model.node(root).name == "Mary\n\u05de\u05e8\u05d9\u05dd"
    assert item(window, root).box_size()[1] > one_line_h
    assert_scene_matches_model(c)


def test_trailing_newline_kept_verbatim(window: MainWindow) -> None:
    root = window.controller.document.model.root_id
    type_text(window, "a")
    press(window, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    press(window, Qt.Key.Key_Return)
    assert window.controller.document.model.node(root).name == "a\n"


def space_event(kind: QEvent.Type, *, autorepeat: bool = False) -> QKeyEvent:
    """A real Space key event (key code Key_Space and text " "), as a keyboard sends it."""
    return QKeyEvent(kind, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier, " ", autorepeat)


def press_space(window: MainWindow, *, autorepeat: bool = False) -> None:
    QApplication.sendEvent(window.view, space_event(QEvent.Type.KeyPress, autorepeat=autorepeat))
    QApplication.sendEvent(window.view, space_event(QEvent.Type.KeyRelease, autorepeat=autorepeat))


def type_real(window: MainWindow, text: str) -> None:
    """Type ``text``, sending spaces as real Key_Space press/release pairs."""
    for ch in text:
        if ch == " ":
            press_space(window)
        else:
            type_text(window, ch)


def vp_mouse(window: MainWindow, kind: QEvent.Type, pos: QPoint) -> None:
    view = window.view
    button = Qt.MouseButton.LeftButton
    event = QMouseEvent(
        kind,
        QPointF(pos),
        QPointF(view.viewport().mapToGlobal(pos)),
        button if kind != QEvent.Type.MouseMove else Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else button,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(view.viewport(), event)


def view_scroll(window: MainWindow) -> tuple[int, int]:
    v = window.view
    return v.horizontalScrollBar().value(), v.verticalScrollBar().value()


def left_drag_pans(window: MainWindow, start: QPoint) -> bool:
    """Left-drag from ``start``; True if the view panned (scrolled or entered pan mode)."""
    before = view_scroll(window)
    vp_mouse(window, QEvent.Type.MouseButtonPress, start)
    panning = window.view.is_panning()
    vp_mouse(window, QEvent.Type.MouseMove, start + QPoint(40, 25))
    vp_mouse(window, QEvent.Type.MouseButtonRelease, start + QPoint(40, 25))
    return panning or view_scroll(window) != before


def test_real_space_key_types_space_while_editing(window: MainWindow) -> None:
    root = window.controller.document.model.root_id
    type_text(window, "Anna")
    press_space(window)
    type_text(window, "Maria")
    press(window, Qt.Key.Key_Return)
    assert window.controller.document.model.node(root).name == "Anna Maria"


@pytest.mark.parametrize("name", ["  Anna   Maria  ", " ", "a  b", "Anna "])
def test_real_spaces_kept_verbatim(window: MainWindow, name: str) -> None:
    root = window.controller.document.model.root_id
    type_real(window, name)
    press(window, Qt.Key.Key_Return)
    assert window.controller.document.model.node(root).name == name


def test_autorepeat_space_while_editing_inserts_spaces(window: MainWindow) -> None:
    root = window.controller.document.model.root_id
    type_text(window, "A")
    QApplication.sendEvent(window.view, space_event(QEvent.Type.KeyPress))
    for _ in range(2):
        QApplication.sendEvent(window.view, space_event(QEvent.Type.KeyRelease, autorepeat=True))
        QApplication.sendEvent(window.view, space_event(QEvent.Type.KeyPress, autorepeat=True))
    QApplication.sendEvent(window.view, space_event(QEvent.Type.KeyRelease))
    type_text(window, "B")
    press(window, Qt.Key.Key_Return)
    assert window.controller.document.model.node(root).name == "A   B"


def test_space_while_editing_does_not_arm_panning(window: MainWindow) -> None:
    root = window.controller.document.model.root_id
    window.view.set_zoom(3.0)
    assert window.scene.editing_node_id == root
    QApplication.sendEvent(window.view, space_event(QEvent.Type.KeyPress))  # held down
    assert not window.view._space_down
    assert not left_drag_pans(window, viewport_point(window, root))
    QApplication.sendEvent(window.view, space_event(QEvent.Type.KeyRelease))
    assert not window.view._space_down
    assert not window.view.is_panning()


def test_space_drag_pans_when_not_editing(window: MainWindow) -> None:
    committed_window(window)
    window.view.set_zoom(3.0)
    p = QPoint(5, 5)
    QApplication.sendEvent(window.view, space_event(QEvent.Type.KeyPress))
    assert window.view._space_down
    before = view_scroll(window)
    assert left_drag_pans(window, p)
    assert view_scroll(window) == (before[0] - 40, before[1] - 25)
    QApplication.sendEvent(window.view, space_event(QEvent.Type.KeyRelease))
    assert not window.view._space_down
    assert not left_drag_pans(window, p)


def test_edit_started_while_space_held_does_not_stay_in_pan_mode(window: MainWindow) -> None:
    c, root = committed_window(window)
    window.view.set_zoom(3.0)
    QApplication.sendEvent(window.view, space_event(QEvent.Type.KeyPress))  # arm pan
    assert window.view._space_down
    press(window, Qt.Key.Key_F2)  # start editing while Space is still held
    assert window.scene.editing_node_id == root
    # a left press now belongs to the editor, not to panning
    assert not left_drag_pans(window, viewport_point(window, root))
    QApplication.sendEvent(window.view, space_event(QEvent.Type.KeyRelease))
    assert not window.view._space_down
    assert not window.view.is_panning()
    type_text(window, "X")
    press_space(window)
    type_text(window, "Y")
    press(window, Qt.Key.Key_Return)
    # the left press placed the text cursor inside "Root"; the typed space must be there
    name = c.document.model.node(root).name
    assert "X Y" in name and name.replace("X Y", "") == "Root"


def test_escape_cancels(window: MainWindow) -> None:
    c, root = committed_window(window)
    runs, undo = c.pipeline_runs, c.undo_stack.undo_count
    press(window, Qt.Key.Key_F2)
    assert window.scene.editing_node_id == root
    type_text(window, "Something else")
    assert item(window, root).text_item.toPlainText() == "Something else"
    press(window, Qt.Key.Key_Escape)
    assert window.scene.editing_node_id is None
    assert c.document.model.node(root).name == "Root"
    assert item(window, root).text_item.toPlainText() == "Root"
    assert c.pipeline_runs == runs and c.undo_stack.undo_count == undo
    assert window.scene.selected_node_id() == root
    press(window, Qt.Key.Key_Escape)  # a second Esc (not editing) clears the selection
    assert window.scene.selected_node_id() is None


def test_unchanged_commit_is_noop(window: MainWindow) -> None:
    c, _root = committed_window(window)
    runs, undo = c.pipeline_runs, c.undo_stack.undo_count
    press(window, Qt.Key.Key_F2)
    press(window, Qt.Key.Key_Return)
    assert c.pipeline_runs == runs and c.undo_stack.undo_count == undo


def test_unedited_name_never_normalized(window: MainWindow) -> None:
    c, root = committed_window(window)
    odd = "a\r\nb\u2029c\re\u0301"  # the editor would show these as plain line breaks
    c.rename(root, odd)
    undo = c.undo_stack.undo_count
    press(window, Qt.Key.Key_F2)
    press(window, Qt.Key.Key_Return)
    assert c.document.model.node(root).name == odd
    assert c.undo_stack.undo_count == undo


@pytest.mark.parametrize(
    ("key", "mods"),
    [
        (Qt.Key.Key_F2, Qt.KeyboardModifier.NoModifier),
        (Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier),
        (Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier),
    ],
)
def test_f2_and_enter_start_editing_selected(
    window: MainWindow, key: Qt.Key, mods: Qt.KeyboardModifier
) -> None:
    c, root = committed_window(window)
    press(window, key, mods)
    assert window.scene.editing_node_id == root
    assert item(window, root).text_item.textCursor().selectedText() == "Root"
    type_text(window, "New")
    press(window, Qt.Key.Key_Return)
    assert c.document.model.node(root).name == "New"


def test_f2_without_selection_does_nothing(window: MainWindow) -> None:
    committed_window(window)
    window.scene.clearSelection()
    press(window, Qt.Key.Key_F2)
    press(window, Qt.Key.Key_Return)
    assert window.scene.editing_node_id is None


def test_edit_button_then_commit(window: MainWindow, qtbot: QtBot) -> None:
    c, root = committed_window(window)
    child = AddChildCommand(root, "Ann")
    c.push(child)
    view = window.view
    qtbot.mouseMove(view.viewport(), QPoint(1, 1))
    qtbot.mouseMove(view.viewport(), viewport_point(window, child.node_id))
    overlay = item(window, child.node_id).overlay
    assert overlay is not None
    qtbot.mouseClick(
        view.viewport(),
        Qt.MouseButton.LeftButton,
        pos=button_vp_rect(window, overlay.edit_button).center().toPoint(),
    )
    assert window.scene.editing_node_id == child.node_id
    type_text(window, "Anna")
    press(window, Qt.Key.Key_Return)
    assert c.document.model.node(child.node_id).name == "Anna"


def test_click_empty_space_commits(window: MainWindow, qtbot: QtBot) -> None:
    c = window.controller
    root = c.document.model.root_id
    type_text(window, "Isaac")
    qtbot.mouseClick(window.view.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(3, 3))
    assert window.scene.editing_node_id is None
    assert not item(window, root).is_editing
    assert c.document.model.node(root).name == "Isaac"
    assert c.undo_stack.undo_count == 1


def test_click_other_node_commits_and_selects_it(window: MainWindow, qtbot: QtBot) -> None:
    c, root = committed_window(window)
    other = AddChildCommand(root, "Other")
    c.push(other)
    window.edit_node(root)
    type_text(window, "Changed")
    qtbot.mouseClick(
        window.view.viewport(), Qt.MouseButton.LeftButton, pos=viewport_point(window, other.node_id)
    )
    assert c.document.model.node(root).name == "Changed"
    assert window.scene.editing_node_id is None
    assert window.scene.selected_node_id() == other.node_id


def test_tab_while_editing_commits_then_adds_child(window: MainWindow) -> None:
    c = window.controller
    model = c.document.model
    root = model.root_id
    type_text(window, "Adam")
    press(window, Qt.Key.Key_Tab)
    assert model.node(root).name == "Adam"
    (child,) = model.children_of(root)
    assert window.scene.editing_node_id == child
    type_text(window, "Seth")
    press(window, Qt.Key.Key_Tab)
    assert model.node(child).name == "Seth"
    (grandchild,) = model.children_of(child)
    type_text(window, "Enosh")
    press(window, Qt.Key.Key_Return)
    assert model.node(grandchild).name == "Enosh"
    # rename root, add, rename child, add, rename grandchild: in that order
    assert c.undo_stack.undo_count == 5
    assert c.undo_stack.undo()
    assert model.node(grandchild).name == ""


def test_add_child_button_while_editing_commits_first(window: MainWindow, qtbot: QtBot) -> None:
    model = window.controller.document.model
    root = model.root_id
    type_text(window, "Noah")
    new_id = click_add_child(window, qtbot, root)
    assert model.node(root).name == "Noah"
    assert window.scene.editing_node_id == new_id


def test_editing_another_node_commits_first(window: MainWindow) -> None:
    c, root = committed_window(window)
    a = AddChildCommand(root, "a")
    c.push(a)
    window.edit_node(a.node_id)
    type_text(window, "A1")
    window.edit_node(root)
    assert c.document.model.node(a.node_id).name == "A1"
    assert window.scene.editing_node_id == root


@pytest.mark.parametrize(
    "reason",
    [
        Qt.FocusReason.ActiveWindowFocusReason,
        Qt.FocusReason.PopupFocusReason,
        Qt.FocusReason.MouseFocusReason,
        Qt.FocusReason.OtherFocusReason,
    ],
)
def test_any_focus_loss_commits(window: MainWindow, reason: Qt.FocusReason) -> None:
    root = window.controller.document.model.root_id
    type_text(window, "Half")
    text_item = item(window, root).text_item
    window.scene.sendEvent(text_item, QFocusEvent(QEvent.Type.FocusOut, reason))
    assert window.controller.document.model.node(root).name == "Half"
    assert window.scene.editing_node_id is None


def test_real_window_deactivation_commits(window: MainWindow, qtbot: QtBot) -> None:
    root = window.controller.document.model.root_id
    type_text(window, "Away")
    other = QWidget()
    qtbot.addWidget(other)
    other.show()
    other.activateWindow()
    qtbot.waitUntil(lambda: window.controller.document.model.node(root).name == "Away")
    assert window.scene.editing_node_id is None


def test_close_while_editing_commits(window: MainWindow, qtbot: QtBot) -> None:
    c = window.controller
    root = c.document.model.root_id
    type_text(window, "\u05e9\u05e8\u05d4")
    window.close()
    assert c.document.model.node(root).name == "\u05e9\u05e8\u05d4"
    assert c.undo_stack.undo_count == 1
    assert window.scene.editing_node_id is None


def three_kids(window: MainWindow) -> tuple[Controller, list[str]]:
    c, root = committed_window(window)
    kids = []
    for name in ("a", "b", "c"):
        cmd = AddChildCommand(root, name)
        c.push(cmd)
        kids.append(cmd.node_id)
    return c, kids


def click_overlay_button(window: MainWindow, qtbot: QtBot, nid: str, which: str) -> NodeItem:
    view = window.view
    it = item(window, nid)
    qtbot.mouseMove(view.viewport(), QPoint(1, 1))
    qtbot.mouseMove(view.viewport(), viewport_point(window, nid))
    overlay = it.overlay
    assert overlay is not None
    button = overlay.add_button if which == "add" else overlay.edit_button
    p = button_vp_rect(window, button).center().toPoint()
    qtbot.mouseMove(view.viewport(), p)
    qtbot.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=p)
    return it


def test_add_child_click_on_node_moved_by_commit(window: MainWindow, qtbot: QtBot) -> None:
    """Regression: the commit on press relayouts and moves the button before release."""
    c, (a, _b, cc) = three_kids(window)
    window.edit_node(a)
    type_text(window, "W" * 40)
    x_before = item(window, cc).pos().x()
    it = click_overlay_button(window, qtbot, cc, "add")
    model = c.document.model
    assert model.node(a).name == "W" * 40
    assert it.pos().x() > x_before  # the target moved during the click
    assert len(model.children_of(cc)) == 1
    assert window.scene.editing_node_id == model.children_of(cc)[0]


def test_edit_click_on_node_moved_by_commit(window: MainWindow, qtbot: QtBot) -> None:
    c, (a, _b, cc) = three_kids(window)
    window.edit_node(a)
    type_text(window, "W" * 40)
    x_before = item(window, cc).pos().x()
    it = click_overlay_button(window, qtbot, cc, "edit")
    assert c.document.model.node(a).name == "W" * 40
    assert it.pos().x() > x_before
    assert window.scene.editing_node_id == cc


def test_rename_relayouts_without_overlap(window: MainWindow) -> None:
    c, root = committed_window(window)
    kids = []
    for name in ("a", "b", "c"):
        cmd = AddChildCommand(root, name)
        c.push(cmd)
        kids.append(cmd.node_id)
    x_c = item(window, kids[2]).pos().x()
    window.edit_node(kids[0])
    type_text(window, "A very long name that needs a much wider box than before")
    press(window, Qt.Key.Key_Return)
    assert item(window, kids[2]).pos().x() > x_c
    assert item(window, kids[0]).box_size()[0] > c.config.min_box_w
    assert_no_overlaps(window)
    assert_scene_matches_model(c)


def test_undo_redo_rename(window: MainWindow) -> None:
    c, root = committed_window(window)
    small = item(window, root).box_size()
    press(window, Qt.Key.Key_F2)
    type_text(window, "\u0645" * 80)
    press(window, Qt.Key.Key_Return)
    big = item(window, root).box_size()
    assert big != small
    assert c.undo_stack.undo()
    assert c.document.model.node(root).name == "Root"
    assert item(window, root).box_size() == small
    assert c.undo_stack.redo()
    assert c.document.model.node(root).name == "\u0645" * 80
    assert item(window, root).box_size() == big
    assert_scene_matches_model(c)


def test_read_only_never_edits(qtbot: QtBot) -> None:
    doc = TreeDocument.new()
    doc.read_only = True
    w = MainWindow(doc)
    qtbot.addWidget(w)
    w.show()
    qtbot.waitExposed(w)
    root = doc.model.root_id
    w.scene.select_node(root)
    w.view.setFocus()
    for key in (Qt.Key.Key_F2, Qt.Key.Key_Return):
        press(w, key)
    w.edit_node(root)
    assert w.scene.editing_node_id is None
    assert not w.rename_node(root, "x")
    assert doc.model.node(root).name == ""


def test_committed_name_persists_through_codec(window: MainWindow) -> None:
    from gentree.core.codec import decode_document, encode_document

    lines = ["\u05d0\u05d1", "\u5f20 e\u0301 \U0001f469\u200d\U0001f467", ""]
    name = "\n".join(lines)
    root = window.controller.document.model.root_id
    for i, line in enumerate(lines):
        if i:
            press(window, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        if line:
            type_text(window, line)
    press(window, Qt.Key.Key_Return)
    assert window.controller.document.model.node(root).name == name
    loaded = decode_document(encode_document(window.controller.document))
    assert loaded.model.node(root).name == name


def test_unencodable_name_rejected(window: MainWindow) -> None:
    from gentree.core.schema import TreeEncodeError

    c = window.controller
    root = c.document.model.root_id
    runs = c.pipeline_runs
    with pytest.raises(TreeEncodeError):
        c.rename(root, "bad\ud800")
    assert not window.rename_node(root, "bad\udfff")
    assert "Name not changed" in window.statusBar().currentMessage()
    assert c.document.model.node(root).name == ""
    assert c.pipeline_runs == runs and c.undo_stack.undo_count == 0


def test_controller_rename_noop_and_read_only(controller: Controller) -> None:
    root = controller.document.model.root_id
    runs = controller.pipeline_runs
    assert not controller.rename(root, "")
    assert controller.pipeline_runs == runs
    assert controller.rename(root, "x")
    controller.document.read_only = True
    assert not controller.rename(root, "y")
    assert controller.document.model.node(root).name == "x"


# --------------------------------------------------------------------- M7


@pytest.fixture
def saving_window(qtbot: QtBot, tmp_path: Path) -> Iterator[MainWindow]:
    w = MainWindow(autosave_path=tmp_path / "doc.gtree")
    qtbot.addWidget(w)
    w.resize(900, 600)
    w.show()
    qtbot.waitExposed(w)
    w.activateWindow()
    yield w
    w.finish()


def service_of(window: MainWindow) -> AutosaveService:
    service = window.controller.autosave
    assert service is not None
    return service


def saved_doc(window: MainWindow) -> TreeDocument:
    service = service_of(window)
    assert service.flush(5)
    return read_document(service.path)


def structure(doc: TreeDocument) -> list[tuple[str, str, str | None, tuple[str, ...]]]:
    m = doc.model
    return [(n, m.node(n).name, m.parent_of(n), m.children_of(n)) for n in m.iter_preorder()]


def test_window_without_path_does_not_autosave(window: MainWindow) -> None:
    assert window.controller.autosave is None
    assert window.save_status.text() == "Autosave off"


def test_opening_does_not_save(saving_window: MainWindow) -> None:
    service = service_of(saving_window)
    assert service.flush(5)
    assert not service.path.exists()


def test_every_action_yields_a_valid_file(saving_window: MainWindow) -> None:
    w = saving_window
    model = w.controller.document.model
    type_text(w, "Adam אדם")
    press(w, Qt.Key.Key_Return)
    assert structure(saved_doc(w)) == structure(w.controller.document)
    press(w, Qt.Key.Key_Tab)  # add child (empty name)
    assert structure(saved_doc(w)) == structure(w.controller.document)
    type_text(w, "张\U0001f469‍\U0001f467")
    press(w, Qt.Key.Key_Tab)  # commit + add grandchild: two actions
    assert structure(saved_doc(w)) == structure(w.controller.document)
    press(w, Qt.Key.Key_Escape)
    for _ in range(3):
        assert w.controller.undo_stack.undo()
        assert structure(saved_doc(w)) == structure(w.controller.document)
    assert w.controller.undo_stack.redo()
    assert structure(saved_doc(w)) == structure(w.controller.document)
    assert len(model) == 2


def test_snapshot_reaches_autosave_once_per_action_after_sync(
    saving_window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = saving_window
    c = w.controller
    calls: list[object] = []
    scene = c.scene
    orig_sync = scene.sync
    service = service_of(w)
    orig_request = service.request_save

    def sync(model, pos):  # type: ignore[no-untyped-def]
        calls.append("sync")
        return orig_sync(model, pos)

    def request_save(snap: FileDict) -> None:
        calls.append(snap)
        orig_request(snap)

    monkeypatch.setattr(scene, "sync", sync)
    monkeypatch.setattr(service, "request_save", request_save)
    root = c.document.model.root_id
    c.document.modified = "2000-01-01T00:00:00+00:00"
    w.view.set_zoom(2.0)
    for action in (
        lambda: c.push(AddChildCommand(root, "a")),
        lambda: c.rename(root, "Ŕ"),
        lambda: c.undo_stack.undo(),
        lambda: c.undo_stack.redo(),
    ):
        calls.clear()
        assert action()
        assert len(calls) == 2 and calls[0] == "sync"
        snap = calls[1]
        assert isinstance(snap, dict)
        loaded = load_document(snap)  # a real, valid snapshot of the current state
        assert structure(loaded) == structure(c.document)
        assert snap["modified"] != "2000-01-01T00:00:00+00:00"
        assert snap["view"]["zoom"] == pytest.approx(2.0)
    calls.clear()
    assert not c.rename(root, "Ŕ")  # no-op: no save
    assert calls == []


def test_status_indicator_saving_saved_failed(
    saving_window: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gentree.core import persistence

    w = saving_window
    c = w.controller
    root = c.document.model.root_id
    c.push(AddChildCommand(root, "a"))
    qtbot.waitUntil(lambda: w.save_status.text() == "Saved", timeout=5000)
    assert w.save_status.toolTip() == str(service_of(w).path)

    def broken(path: Path, data: bytes) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(persistence, "atomic_write", broken)
    service_of(w)._sleep = lambda _s: None  # type: ignore[attr-defined]
    c.push(AddChildCommand(root, "b"))
    qtbot.waitUntil(lambda: w.save_status.text() == "Save failed", timeout=5000)
    assert "disk full" in w.save_status.toolTip()
    # A later attempt that is still running keeps the failure visible...
    w._on_save_event(SaveEvent(SaveState.SAVING, service_of(w).path))
    assert w.save_status.text() == "Save failed"
    assert c.last_error is None  # the pipeline itself was fine
    # ...until a save succeeds.
    monkeypatch.undo()
    c.push(AddChildCommand(root, "c"))
    qtbot.waitUntil(lambda: w.save_status.text() == "Saved", timeout=5000)
    assert len(saved_doc(w).model) == 4


def test_status_shows_saving(saving_window: MainWindow) -> None:
    path = service_of(saving_window).path
    saving_window._on_save_event(SaveEvent(SaveState.SAVING, path))
    assert saving_window.save_status.text() == "Saving…"


def test_unencodable_snapshot_reported_as_failed_save(
    saving_window: MainWindow, qtbot: QtBot
) -> None:
    w = saving_window
    c = w.controller
    root = c.document.model.root_id
    # programmatic only: the UI path rejects such names before committing (M6)
    assert c.push(RenameCommand(root, "bad\ud800"))
    qtbot.waitUntil(lambda: w.save_status.text() == "Save failed", timeout=5000)
    assert c.last_error is None
    assert c.push(RenameCommand(root, "good"))
    qtbot.waitUntil(lambda: w.save_status.text() == "Saved", timeout=5000)
    assert saved_doc(w).model.root.name == "good"


def test_close_commits_edit_then_flushes(saving_window: MainWindow) -> None:
    w = saving_window
    order: list[str] = []
    orig_commit, orig_shutdown = w.scene.commit_edit, w.controller.shutdown

    def commit() -> None:
        order.append("commit")
        orig_commit()

    def shutdown(timeout: float = 5.0) -> bool:
        order.append(f"flush {timeout}")
        return orig_shutdown(timeout)

    w.scene.commit_edit = commit  # type: ignore[method-assign]
    w.controller.shutdown = shutdown  # type: ignore[method-assign]
    type_text(w, "Typed before close ש")
    w.close()
    assert order == ["commit", "flush 5.0"]
    path = service_of(w).path
    assert read_document(path).model.root.name == "Typed before close ש"
    w.close()  # closing again is harmless
    assert order == ["commit", "flush 5.0"]


def test_read_only_document_is_never_autosaved(qtbot: QtBot, tmp_path: Path) -> None:
    doc = TreeDocument.new()
    doc.read_only = True
    w = MainWindow(doc, autosave_path=tmp_path / "ro.gtree")
    qtbot.addWidget(w)
    assert w.controller.autosave is None
    w.close()
    assert not (tmp_path / "ro.gtree").exists()


def test_untitled_path_and_reopen(qtbot: QtBot, tmp_path: Path) -> None:
    from PySide6.QtCore import QStandardPaths

    from gentree.app import load_untitled

    assert QStandardPaths.isTestModeEnabled()
    path = tmp_path / "untitled.gtree"
    assert load_untitled(path) is None
    path.write_bytes(b"garbage")
    assert load_untitled(path) is None
    w = MainWindow(autosave_path=path)
    qtbot.addWidget(w)
    type_text(w, "Kept")
    w.close()
    doc = load_untitled(path)
    assert doc is not None and doc.model.root.name == "Kept"
    assert backup_path(path).read_bytes() == b"garbage"  # pre-session file kept once


# --------------------------------------------------------------------- M8


class FakeDialogs(FileDialogs):
    """Scripted dialogs: never shows anything modal."""

    def __init__(self) -> None:
        self.open_answers: list[Path | None] = []
        self.save_answers: list[Path | None] = []
        self.confirm_answers: list[bool] = []
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.confirms: list[str] = []

    def open_path(self, parent: QWidget, start: Path | None) -> Path | None:
        return self.open_answers.pop(0)

    def save_path(self, parent: QWidget, suggested: Path | None) -> Path | None:
        return self.save_answers.pop(0)

    def error(self, parent: QWidget, title: str, text: str) -> None:
        self.errors.append(text)

    def warning(self, parent: QWidget, title: str, text: str) -> None:
        self.warnings.append(text)

    def confirm(self, parent: QWidget, title: str, text: str) -> bool:
        self.confirms.append(text)
        return self.confirm_answers.pop(0)


def files_window(
    qtbot: QtBot, data: Path, document: TreeDocument | None = None, path: Path | None = None
) -> MainWindow:
    untitled = data / "untitled.gtree"
    w = MainWindow(
        document,
        autosave_path=path or untitled,
        untitled_path=untitled,
        recent=RecentFiles(data / "recent.json"),
        dialogs=FakeDialogs(),
    )
    qtbot.addWidget(w)
    w.resize(900, 600)
    w.show()
    qtbot.waitExposed(w)
    w.activateWindow()
    return w


def fake(w: MainWindow) -> FakeDialogs:
    assert isinstance(w.dialogs, FakeDialogs)
    return w.dialogs


def write_tree(path: Path, *names: str, version: int | None = None) -> TreeDocument:
    doc = TreeDocument.new()
    stack = UndoStack(doc.model)
    stack.push(RenameCommand(doc.model.root_id, names[0]))
    for name in names[1:]:
        stack.push(AddChildCommand(doc.model.root_id, name))
    snap = dump_document(doc)
    if version is not None:
        snap["version"] = version
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(BsonCodec().encode(snap))
    return doc


def names(doc: TreeDocument) -> list[str]:
    return [doc.model.node(n).name for n in doc.model.iter_preorder()]


def lock_is_free(path: Path) -> bool:
    lock = QLockFile(str(path) + ".lock")
    lock.setStaleLockTime(0)
    if lock.tryLock(0):
        lock.unlock()
        return True
    return False


@pytest.fixture
def data(tmp_path: Path) -> Path:
    return tmp_path / "data"


def test_file_menu_actions_and_shortcuts(qtbot: QtBot, data: Path) -> None:
    w = files_window(qtbot, data)
    menus = [a.text().replace("&", "") for a in w.menuBar().actions()]
    assert menus[0] == "File"
    assert w.new_action.shortcut() == QKeySequence(QKeySequence.StandardKey.New)
    assert w.open_action.shortcut() == QKeySequence(QKeySequence.StandardKey.Open)
    assert w.save_action.shortcut() == QKeySequence(QKeySequence.StandardKey.Save)
    assert w.save_as_action.shortcut() == QKeySequence("Ctrl+Shift+S")
    assert w.windowTitle() == "Gentree"
    assert w.is_untitled and w.holds_lock


def test_untitled_save_as_moves_and_keeps_autosaving(
    qtbot: QtBot, data: Path, tmp_path: Path
) -> None:
    w = files_window(qtbot, data)
    untitled = data / "untitled.gtree"
    type_text(w, "Adam")
    press(w, Qt.Key.Key_Tab)  # commits root, adds a child
    type_text(w, "Seth")  # left open: Save As must commit it first
    target = tmp_path / "docs" / "family"
    fake(w).save_answers.append(target)
    assert w.save_as()
    saved = target.with_suffix(".gtree")
    assert w.file_path == saved and not w.is_untitled
    assert names(read_document(saved)) == ["Adam", "Seth"]
    assert not untitled.exists()  # next launch starts fresh
    assert w.windowTitle() == "family.gtree — Gentree"
    assert lock_is_free(untitled) and not lock_is_free(saved)
    assert w.recent.paths() == [saved]
    assert w.controller.undo_stack.undo_count == 3  # history kept across Save As
    # later actions autosave to the new file, never to untitled
    w.add_child(w.controller.document.model.root_id)
    press(w, Qt.Key.Key_Escape)
    service = w.controller.autosave
    assert service is not None and service.path == saved and service.flush(5)
    assert len(read_document(saved).model) == 3
    assert not untitled.exists()
    assert read_document(saved).title == "family"


def test_save_as_cancel_and_locked_target(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    w = files_window(qtbot, data)
    fake(w).save_answers.append(None)
    assert not w.save_as()
    other = tmp_path / "busy.gtree"
    holder = QLockFile(str(other) + ".lock")
    assert holder.tryLock(0)
    try:
        assert not w.save_as(other)
        assert "open in another" in fake(w).errors[-1]
        assert w.is_untitled and w.holds_lock
    finally:
        holder.unlock()


def test_save_as_write_failure_keeps_old_target(
    qtbot: QtBot, data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gentree.core import persistence

    w = files_window(qtbot, data)
    type_text(w, "Keep")
    press(w, Qt.Key.Key_Return)
    real = persistence.atomic_write
    bad = tmp_path / "bad.gtree"

    def refuse(path: Path, data_: bytes) -> None:
        if path == bad:
            raise PermissionError("denied")
        real(path, data_)

    monkeypatch.setattr(persistence, "atomic_write", refuse)
    monkeypatch.setattr(
        main_window_module, "AutosaveService", partial(AutosaveService, sleep=lambda _s: None)
    )
    assert not w.save_as(bad)
    assert "denied" in fake(w).errors[-1]
    assert w.is_untitled and lock_is_free(bad)
    w.controller.rename(w.controller.document.model.root_id, "Still untitled")
    service = w.controller.autosave
    assert service is not None and service.flush(5)
    assert names(read_document(data / "untitled.gtree")) == ["Still untitled"]


def test_ctrl_s_saves_named_and_save_as_for_untitled(
    qtbot: QtBot, data: Path, tmp_path: Path
) -> None:
    w = files_window(qtbot, data)
    fake(w).save_answers.append(None)
    assert not w.save()  # untitled -> Save As (cancelled here)
    assert w.save_as(tmp_path / "n.gtree")
    type_text(w, "x")  # nothing in edit; F2 then type
    press(w, Qt.Key.Key_F2)
    type_text(w, "Named")
    assert w.save()  # commits the edit and writes now
    assert names(read_document(tmp_path / "n.gtree")) == ["Named"]


def test_open_switches_document_cleanly(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    other = tmp_path / "other.gtree"
    write_tree(other, "אברהם", "张")
    w = files_window(qtbot, data)
    old_scene_ids = set(w.scene.node_items())
    type_text(w, "Typed")  # open edit: committed and flushed before switching
    fake(w).open_answers.append(other)
    assert w.open_document()
    assert names(read_document(data / "untitled.gtree")) == ["Typed"]
    assert lock_is_free(data / "untitled.gtree") and not lock_is_free(other)
    assert names(w.controller.document) == ["אברהם", "张"]
    assert w.controller.undo_stack.undo_count == 0  # fresh history
    assert not set(w.scene.node_items()) & old_scene_ids
    assert w.scene.editing_node_id is None
    assert w.file_path == other and w.recent.paths() == [other]
    assert w.windowTitle() == "other.gtree — Gentree"
    assert_scene_matches_model(w.controller)
    w.add_child(w.controller.document.model.root_id)
    press(w, Qt.Key.Key_Escape)
    service = w.controller.autosave
    assert service is not None and service.path == other and service.flush(5)
    assert len(read_document(other).model) == 3
    assert names(read_document(Path(str(other) + ".bak"))) == ["אברהם", "张"]
    # opening the same file again is a no-op
    assert w.open_document(other)
    assert w.controller.undo_stack.undo_count == 1


@pytest.mark.parametrize(
    ("content", "fragment"),
    [
        (b"garbage", "damaged"),
        (b"", "empty"),
    ],
)
def test_open_invalid_file_leaves_state_untouched(
    qtbot: QtBot, data: Path, tmp_path: Path, content: bytes, fragment: str
) -> None:
    w = files_window(qtbot, data)
    type_text(w, "Mine")
    press(w, Qt.Key.Key_Return)
    doc = w.controller.document
    bad = tmp_path / "bad.gtree"
    bad.write_bytes(content)
    assert not w.open_document(bad)
    assert fragment in fake(w).errors[-1] and "bad.gtree" in fake(w).errors[-1]
    assert w.controller.document is doc and names(doc) == ["Mine"]
    assert w.is_untitled and w.holds_lock and w.controller.autosave is not None
    assert w.controller.undo_stack.undo_count == 1
    assert w.recent.paths() == []


def test_open_structurally_invalid_file(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    w = files_window(qtbot, data)
    bad = tmp_path / "two_roots.gtree"
    doc = write_tree(bad, "a", "b")
    snap = dump_document(doc)
    snap["nodes"][1]["parent_id"] = None
    bad.write_bytes(BsonCodec().encode(snap))
    assert not w.open_document(bad)
    assert fake(w).errors and "two_roots.gtree" in fake(w).errors[-1]
    assert w.is_untitled


def test_open_missing_file_prunes_recent(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    w = files_window(qtbot, data)
    gone = tmp_path / "gone.gtree"
    w.recent.add(gone)
    assert not w.open_document(gone)
    assert "does not exist" in fake(w).errors[-1]
    assert w.recent.paths() == []


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX permissions")
def test_open_unreadable_file(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    w = files_window(qtbot, data)
    secret = tmp_path / "secret.gtree"
    write_tree(secret, "s")
    secret.chmod(0)
    try:
        assert not w.open_document(secret)
    finally:
        secret.chmod(0o644)
    assert "permission" in fake(w).errors[-1]
    assert w.is_untitled


def test_open_newer_version_read_only(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    newer = tmp_path / "newer.gtree"
    write_tree(newer, "Future")
    raw = BsonCodec().decode(newer.read_bytes())
    raw["version"] = 99
    newer.write_bytes(BsonCodec().encode(raw))
    w = files_window(qtbot, data)
    assert w.open_document(newer)
    assert w.controller.document.read_only
    assert "newer version" in fake(w).warnings[-1]
    assert w.read_only_label.isVisible() or not w.isVisible()
    assert w.read_only_label.text() == READ_ONLY_NEWER
    assert w.windowTitle().endswith("[Read-only]")
    assert w.controller.autosave is None and not w.holds_lock
    assert lock_is_free(newer)
    assert w.add_child(w.controller.document.model.root_id) is None
    w.edit_node(w.controller.document.model.root_id)
    assert w.scene.editing_node_id is None
    assert not w.save_as(tmp_path / "copy.gtree")
    assert not (tmp_path / "copy.gtree").exists()
    raw_after = BsonCodec().decode(newer.read_bytes())
    assert raw_after["version"] == 99  # never rewritten


def test_second_instance_in_process_is_read_only(qtbot: QtBot, data: Path) -> None:
    write_tree(data / "untitled.gtree", "Shared")
    first = files_window(qtbot, data, load_untitled(data / "untitled.gtree"))
    second = files_window(qtbot, data, load_untitled(data / "untitled.gtree"))
    assert not first.controller.document.read_only and first.holds_lock
    assert second.controller.document.read_only and not second.holds_lock
    assert second.read_only_reason == READ_ONLY_LOCKED
    assert second.read_only_label.text() == READ_ONLY_LOCKED
    assert second.windowTitle() == "Gentree [Read-only]"
    assert second.controller.autosave is None
    assert names(second.controller.document) == ["Shared"]
    # the read-only copy can be saved elsewhere and becomes writable there
    target = data.parent / "copy.gtree"
    assert second.save_as(target)
    assert not second.controller.document.read_only and second.holds_lock
    assert second.read_only_label.isHidden()
    assert names(read_document(target)) == ["Shared"]
    assert (data / "untitled.gtree").exists()  # the other instance's untitled is untouched
    first.close()
    assert lock_is_free(data / "untitled.gtree")
    assert not Path(str(data / "untitled.gtree") + ".lock").exists()


def test_open_file_locked_by_other_window(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    shared = tmp_path / "shared.gtree"
    write_tree(shared, "S")
    first = files_window(qtbot, data)
    assert first.open_document(shared)
    second = files_window(qtbot, tmp_path / "data2")
    assert second.open_document(shared)
    assert second.controller.document.read_only
    assert READ_ONLY_LOCKED in fake(second).warnings
    first.close()
    third = files_window(qtbot, tmp_path / "data3")
    assert third.open_document(shared)
    assert not third.controller.document.read_only


LOCK_HOLDER = """
import sys
from pathlib import Path
from gentree.app import create_app, untitled_path
from gentree.ui.main_window import MainWindow
app = create_app(sys.argv)
path = untitled_path()
w = MainWindow(None, autosave_path=path, untitled_path=path)
print("LOCKED" if w.holds_lock else "NOLOCK", flush=True)
sys.stdin.readline()
"""


def test_second_instance_subprocess_and_stale_lock(qtbot: QtBot, tmp_path: Path) -> None:
    """Another process holds the untitled lock: we open read-only. After that
    process is SIGKILLed its stale lock is recovered."""
    data = tmp_path / "shared-data"
    src = str(Path(__file__).resolve().parents[2] / "src")
    env = {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONPATH": os.pathsep.join(p for p in (src, os.environ.get("PYTHONPATH", "")) if p),
        "GENTREE_DATA_DIR": str(data),
    }
    proc = subprocess.Popen(
        [sys.executable, "-c", LOCK_HOLDER],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == b"LOCKED"
        second = files_window(qtbot, data)
        assert second.controller.document.read_only
        assert second.read_only_reason == READ_ONLY_LOCKED
        second.close()
    finally:
        proc.kill()  # crash: the lock file stays behind
        proc.wait(10)
    assert Path(str(data / "untitled.gtree") + ".lock").exists()
    third = files_window(qtbot, data)
    assert not third.controller.document.read_only and third.holds_lock


def test_new_from_named_and_from_untitled(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    w = files_window(qtbot, data)
    type_text(w, "Draft")
    press(w, Qt.Key.Key_Return)
    # untitled with content: asks first
    fake(w).confirm_answers.append(False)
    assert not w.new_document()
    assert names(w.controller.document) == ["Draft"]
    fake(w).confirm_answers.append(True)
    assert w.new_document()
    assert names(w.controller.document) == [""]
    assert w.scene.editing_node_id == w.controller.document.model.root_id
    assert w.controller.undo_stack.undo_count == 0
    untitled = data / "untitled.gtree"
    assert names(read_document(untitled)) == [""]
    assert names(read_document(Path(str(untitled) + ".bak"))) == ["Draft"]
    # from a named file: no question, the named file stays as it was
    named = tmp_path / "named.gtree"
    write_tree(named, "Named")
    assert w.open_document(named)
    asked = len(fake(w).confirms)
    assert w.new_document()
    assert len(fake(w).confirms) == asked
    assert w.is_untitled and lock_is_free(named)
    assert names(read_document(named)) == ["Named"]


def test_new_blank_untitled_does_not_ask(qtbot: QtBot, data: Path) -> None:
    w = files_window(qtbot, data)
    assert w.new_document()
    assert fake(w).confirms == []


def test_recent_menu(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    a, b = tmp_path / "a.gtree", tmp_path / "b.gtree"
    write_tree(a, "A")
    write_tree(b, "B")
    w = files_window(qtbot, data)
    assert w.open_document(a)
    assert w.open_document(b)
    assert w.open_document(a)
    assert w.recent.paths() == [a, b]
    assert RecentFiles(data / "recent.json").paths() == [a, b]  # stored under data_dir
    b.unlink()
    w.rebuild_recent_menu()
    entries = [act for act in w.recent_menu.actions() if act.data()]
    assert [Path(act.data()) for act in entries] == [a]
    assert w.recent.paths() == [a]
    w.new_document()
    entries[0].trigger()
    assert w.file_path == a
    clear = next(act for act in w.recent_menu.actions() if act.text() == "Clear List")
    clear.trigger()
    assert w.recent.paths() == []


def test_startup_reopens_untitled(qtbot: QtBot, data: Path) -> None:
    from gentree import app

    write_tree(data / "untitled.gtree", "Yesterday")
    doc = app.load_untitled(data / "untitled.gtree")
    w = files_window(qtbot, data, doc)
    assert names(w.controller.document) == ["Yesterday"]
    assert w.scene.editing_node_id is None
    assert w.holds_lock


def test_close_releases_lock(qtbot: QtBot, data: Path) -> None:
    w = files_window(qtbot, data)
    lock_file = Path(str(data / "untitled.gtree") + ".lock")
    assert lock_file.exists()
    w.close()
    assert not lock_file.exists()


# ------------------------------------------------------------- M8 fixes


def test_stale_status_event_from_other_service_is_ignored(qtbot: QtBot, data: Path) -> None:
    w = files_window(qtbot, data)
    w._on_save_event(SaveEvent(SaveState.FAILED, data / "elsewhere.gtree", "old failure"))
    assert w.save_status.text() != "Save failed"
    service = w.controller.autosave
    assert service is not None
    w._on_save_event(SaveEvent(SaveState.FAILED, service.path, "mine"))
    assert w.save_status.text() == "Save failed"


def test_failed_save_of_old_document_reported_on_switch(
    qtbot: QtBot, data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: A's failed final save must not mark B failed, but must be told."""
    from gentree.core import persistence

    a, b = tmp_path / "a.gtree", tmp_path / "b.gtree"
    write_tree(a, "A")
    write_tree(b, "B")
    monkeypatch.setattr(
        main_window_module, "AutosaveService", partial(AutosaveService, sleep=lambda _s: None)
    )
    w = files_window(qtbot, data, read_document(a), a)
    real = persistence.atomic_write

    def refuse_a(path: Path, payload: bytes) -> None:
        if path == a:
            raise PermissionError("read-only folder")
        real(path, payload)

    monkeypatch.setattr(persistence, "atomic_write", refuse_a)
    w.controller.push(AddChildCommand(w.controller.document.model.root_id, "x"))
    assert w.open_document(b)
    qtbot.wait(50)  # deliver A's queued status events
    assert w.save_status.text() != "Save failed"
    assert w.last_switch_problem is not None and "a.gtree" in w.last_switch_problem
    assert "a.gtree" in w.statusBar().currentMessage()
    w.controller.push(AddChildCommand(w.controller.document.model.root_id, "y"))
    qtbot.waitUntil(lambda: w.save_status.text() == "Saved", timeout=3000)


def test_successful_switch_reports_nothing(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    b = tmp_path / "b.gtree"
    write_tree(b, "B")
    w = files_window(qtbot, data)
    type_text(w, "ok")
    assert w.open_document(b)
    assert w.last_switch_problem is None


def test_save_as_onto_untitled_path_is_refused_once(qtbot: QtBot, data: Path) -> None:
    """Regression: no save()/save_as() ping-pong (dialog loop)."""
    w = files_window(qtbot, data)
    type_text(w, "x")
    fake(w).save_answers.extend([data / "untitled.gtree"] * 3)
    assert not w.save_as()
    assert len(fake(w).save_answers) == 2  # exactly one dialog
    assert "different location" in fake(w).errors[-1]
    assert w.is_untitled and w.holds_lock
    assert not w.save()  # Ctrl+S on untitled: one dialog again, refused again
    assert len(fake(w).save_answers) == 1


def test_read_only_save_onto_own_path_is_refused_once(qtbot: QtBot, data: Path) -> None:
    first = files_window(qtbot, data)
    second = files_window(qtbot, data)
    assert second.controller.document.read_only
    fake(second).save_answers.extend([data / "untitled.gtree"] * 3)
    assert not second.save()
    assert len(fake(second).save_answers) == 2
    assert fake(second).errors
    first.close()


def test_save_as_onto_own_named_path_writes_now(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    named = tmp_path / "n.gtree"
    write_tree(named, "N")
    w = files_window(qtbot, data, read_document(named), named)
    w.controller.rename(w.controller.document.model.root_id, "N2")
    assert w.save_as(named)
    assert fake(w).errors == [] and fake(w).save_answers == []
    assert names(read_document(named)) == ["N2"]


# --------------------------------------------------------------------- M9


def test_edit_menu_and_all_shortcuts(qtbot: QtBot, data: Path) -> None:
    w = files_window(qtbot, data)
    menus = [a.text().replace("&", "") for a in w.menuBar().actions()]
    assert menus == ["File", "Edit", "View"]
    assert w.undo_action.shortcut() == QKeySequence(QKeySequence.StandardKey.Undo)
    assert w.redo_action.shortcuts() == [QKeySequence("Ctrl+Shift+Z"), QKeySequence("Ctrl+Y")]
    expected = {
        w.new_action: "Ctrl+N",
        w.open_action: "Ctrl+O",
        w.save_action: "Ctrl+S",
        w.save_as_action: "Ctrl+Shift+S",
        w.undo_action: "Ctrl+Z",
        w.redo_action: "Ctrl+Shift+Z",
        w.fit_action: "Ctrl+0",
    }
    for action, keys in expected.items():
        assert action.shortcut() == QKeySequence(keys), action.text()
        assert action in w.actions()  # window-wide shortcut
    assert w.animate_action.isCheckable() and w.animate_action.isChecked()


def test_undo_redo_actions_state_and_text(qtbot: QtBot, data: Path) -> None:
    w = files_window(qtbot, data)
    # editing without changes: nothing to undo
    assert w.scene.editing_node_id is not None
    assert not w.undo_action.isEnabled() and not w.redo_action.isEnabled()
    assert w.undo_action.text() == "&Undo"
    type_text(w, "Root")
    # a changed name being edited: Undo (revert the typing) is available
    assert w.undo_action.isEnabled() and w.undo_action.text() == "&Undo Rename"
    press(w, Qt.Key.Key_Return)
    assert w.undo_action.isEnabled() and w.undo_action.text() == "&Undo Rename"
    w.add_child(w.controller.document.model.root_id)
    assert w.undo_action.text() == "&Undo Add Child"
    w.undo_action.trigger()  # commits the (unchanged) edit, undoes Add Child
    assert w.redo_action.isEnabled() and w.redo_action.text() == "&Redo Add Child"
    assert w.undo_action.text() == "&Undo Rename"
    w.undo_action.trigger()
    assert not w.undo_action.isEnabled() and w.undo_action.text() == "&Undo"
    w.redo_action.trigger()
    w.redo_action.trigger()
    assert not w.redo_action.isEnabled()
    assert len(w.controller.document.model) == 2
    # a new action clears redo
    w.undo_action.trigger()
    w.controller.rename(w.controller.document.model.root_id, "Other")
    assert not w.redo_action.isEnabled()


def test_undo_redo_through_pipeline_file_equals_model(saving_window: MainWindow) -> None:
    w = saving_window
    type_text(w, "Adam")
    press(w, Qt.Key.Key_Tab)
    type_text(w, "Seth שת")
    press(w, Qt.Key.Key_Tab)
    type_text(w, "Enosh")
    press(w, Qt.Key.Key_Return)
    states = [structure(w.controller.document)]
    runs = w.controller.pipeline_runs
    while w.undo_action.isEnabled():
        w.undo_action.trigger()
        assert structure(saved_doc(w)) == structure(w.controller.document)
        states.append(structure(w.controller.document))
    assert w.controller.pipeline_runs == runs + 5  # one pipeline run per undo
    assert_scene_matches_model(w.controller)
    while w.redo_action.isEnabled():
        w.redo_action.trigger()
        assert structure(saved_doc(w)) == structure(w.controller.document)
    assert structure(w.controller.document) == states[0]
    assert_scene_matches_model(w.controller)


def activate(qtbot: QtBot, w: MainWindow) -> None:
    """Window shortcuts only fire in the active window (offscreen too)."""
    w.activateWindow()
    qtbot.waitUntil(w.isActiveWindow, timeout=3000)


def test_keyboard_undo_redo(qtbot: QtBot, data: Path) -> None:
    w = files_window(qtbot, data)
    model = w.controller.document.model
    type_text(w, "R")
    press(w, Qt.Key.Key_Return)
    w.add_child(model.root_id)
    press(w, Qt.Key.Key_Escape)  # leave the new child's editor
    activate(qtbot, w)
    w.view.setFocus()
    qtbot.keyClick(w.view, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert len(model) == 1
    qtbot.keyClick(
        w.view,
        Qt.Key.Key_Z,
        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
    )
    assert len(model) == 2
    qtbot.keyClick(w.view, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    qtbot.keyClick(w.view, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    assert len(model) == 2


def test_undo_while_editing_commits_first(qtbot: QtBot, data: Path) -> None:
    w = files_window(qtbot, data)
    model = w.controller.document.model
    root = model.root_id
    activate(qtbot, w)
    type_text(w, "Typed")
    assert w.scene.editing_node_id == root
    # Ctrl+Z reaches the window's Undo (not the text editor's own undo)
    qtbot.keyClick(w.view, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert w.scene.editing_node_id is None
    assert model.node(root).name == ""  # the committed rename was undone
    assert w.redo_action.text() == "&Redo Rename"
    w.redo_action.trigger()
    assert model.node(root).name == "Typed"
    assert item(w, root).label == "Typed"


def test_redo_shortcut_while_editing_commits_first(qtbot: QtBot, data: Path) -> None:
    w = files_window(qtbot, data)
    model = w.controller.document.model
    c = AddChildCommand(model.root_id, "kid")
    w.controller.push(c)
    w.undo()
    activate(qtbot, w)
    w.edit_node(model.root_id)
    type_text(w, "Root")
    qtbot.keyClick(w.view, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    # the commit cleared redo; the name is kept, nothing crashed
    assert model.node(model.root_id).name == "Root"
    assert w.scene.editing_node_id is None
    assert c.node_id not in model


def test_undo_cap_200_through_ui(qtbot: QtBot, data: Path) -> None:
    w = files_window(qtbot, data)
    w.set_animations_enabled(False)
    root = w.controller.document.model.root_id
    press(w, Qt.Key.Key_Escape)
    for _ in range(205):
        assert w.add_child(root) is not None
        press(w, Qt.Key.Key_Escape)
    undone = 0
    while w.undo_action.isEnabled():
        w.undo_action.trigger()
        undone += 1
    assert undone == 200
    assert len(w.controller.document.model) == 6  # the 5 oldest adds stay
    assert_scene_matches_model(w.controller)


def test_read_only_disables_undo_redo(qtbot: QtBot, data: Path) -> None:
    first = files_window(qtbot, data)
    type_text(first, "x")
    press(first, Qt.Key.Key_Return)
    second = files_window(qtbot, data, load_untitled(data / "untitled.gtree"))
    assert second.controller.document.read_only
    assert not second.undo_action.isEnabled() and not second.redo_action.isEnabled()
    assert not second.undo() and not second.redo()
    assert not second.controller.undo()
    first.close()


def test_switching_document_resets_history_actions(
    qtbot: QtBot, data: Path, tmp_path: Path
) -> None:
    other = tmp_path / "o.gtree"
    write_tree(other, "O")
    w = files_window(qtbot, data)
    type_text(w, "x")
    press(w, Qt.Key.Key_Return)
    assert w.undo_action.isEnabled()
    assert w.open_document(other)
    assert not w.undo_action.isEnabled() and w.undo_action.text() == "&Undo"


def test_animation_toggle_persisted(qtbot: QtBot, data: Path) -> None:
    prefs_path = data / "preferences.json"
    w = MainWindow(preferences=Preferences(prefs_path), autosave_path=None)
    qtbot.addWidget(w)
    assert w.scene.animations_enabled
    w.animate_action.trigger()  # off
    assert not w.animate_action.isChecked() and not w.scene.animations_enabled
    assert Preferences(prefs_path).animations is False
    root = w.controller.document.model.root_id
    a = AddChildCommand(root, "a")
    w.controller.push(a)
    w.controller.push(AddChildCommand(root, "b"))
    w.controller.push(AddChildCommand(a.node_id, "a1"))
    w.add_child(a.node_id)
    assert not w.scene.is_animating()
    # a new window picks the preference up
    w2 = MainWindow(preferences=Preferences(prefs_path))
    qtbot.addWidget(w2)
    assert not w2.animate_action.isChecked() and not w2.scene.animations_enabled
    w2.animate_action.trigger()  # back on
    assert Preferences(prefs_path).animations is True
    assert w2.scene.animations_enabled


def test_disabling_animation_mid_flight_snaps(qtbot: QtBot, data: Path) -> None:
    w = files_window(qtbot, data)
    root = w.controller.document.model.root_id
    a = AddChildCommand(root, "a")
    w.controller.push(a)
    w.controller.push(AddChildCommand(root, "b"))
    w.controller.push(AddChildCommand(a.node_id, "a1"))
    w.add_child(a.node_id)
    assert w.scene.is_animating()
    w.set_animations_enabled(False)
    assert not w.scene.is_animating()
    for it in w.scene.node_items().values():
        assert it.transform().isIdentity()


def test_view_saved_on_close_when_only_view_changed(
    qtbot: QtBot, data: Path, tmp_path: Path
) -> None:
    named = tmp_path / "v.gtree"
    write_tree(named, "V", "c1", "c2")
    w = files_window(qtbot, data, read_document(named), named)
    w.view.set_zoom(2.0)
    service = w.controller.autosave
    assert service is not None
    w.close()
    assert read_document(named).view.zoom == pytest.approx(2.0)
    assert service.saves_written == 1


def test_unchanged_view_not_saved_on_close(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    named = tmp_path / "v.gtree"
    write_tree(named, "V")
    before = named.read_bytes()
    w = files_window(qtbot, data, read_document(named), named)
    service = w.controller.autosave
    assert service is not None
    w.close()
    assert service.saves_written == 0
    assert named.read_bytes() == before


def test_new_untitled_never_created_by_view_change(qtbot: QtBot, data: Path) -> None:
    w = files_window(qtbot, data)
    w.view.set_zoom(2.5)
    w.close()
    assert not (data / "untitled.gtree").exists()


def test_view_saved_when_switching_documents(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    a, b = tmp_path / "a.gtree", tmp_path / "b.gtree"
    write_tree(a, "A")
    write_tree(b, "B")
    w = files_window(qtbot, data, read_document(a), a)
    w.view.set_zoom(0.5)
    assert w.open_document(b)
    assert read_document(a).view.zoom == pytest.approx(0.5)


def test_case_variant_path_is_same_open_file(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    named = tmp_path / "family.gtree"
    write_tree(named, "F")
    variant = tmp_path / "FAMILY.gtree"
    if not variant.exists():
        pytest.skip("case-sensitive file system")
    w = files_window(qtbot, data, read_document(named), named)
    assert w.open_document(variant)
    assert w.file_path == named
    assert not w.controller.document.read_only and w.holds_lock
    assert fake(w).warnings == [] and fake(w).errors == []


# ------------------------------------------------------------- M9 fixes


def test_real_open_and_save_as_actions_raise_nothing(
    qtbot: QtBot, data: Path, tmp_path: Path
) -> None:
    """Regression: QAction.triggered(bool) must not reach open_document/save_as as a path."""
    other = tmp_path / "o.gtree"
    write_tree(other, "O")
    w = files_window(qtbot, data)
    with qtbot.captureExceptions() as exceptions:
        fake(w).open_answers.append(other)
        w.open_action.trigger()
        fake(w).save_answers.append(tmp_path / "copy")
        w.save_as_action.trigger()
    assert exceptions == []
    assert w.file_path == tmp_path / "copy.gtree"
    assert names(read_document(tmp_path / "copy.gtree")) == ["O"]


def test_real_shortcuts_open_and_save_as(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    other = tmp_path / "o.gtree"
    write_tree(other, "O")
    w = files_window(qtbot, data)
    press(w, Qt.Key.Key_Escape)
    activate(qtbot, w)
    w.view.setFocus()
    with qtbot.captureExceptions() as exceptions:
        fake(w).open_answers.append(other)
        qtbot.keyClick(w.view, Qt.Key.Key_O, Qt.KeyboardModifier.ControlModifier)
        fake(w).save_answers.append(tmp_path / "via-shortcut.gtree")
        qtbot.keyClick(
            w.view,
            Qt.Key.Key_S,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
        )
    assert exceptions == []
    assert fake(w).open_answers == [] and fake(w).save_answers == []
    assert w.file_path == tmp_path / "via-shortcut.gtree"


def test_every_action_triggers_without_exceptions(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    """Audit: trigger every QAction of the window (dialogs answer 'cancel')."""
    recent = tmp_path / "r.gtree"
    write_tree(recent, "R")
    w = files_window(qtbot, data)
    w.recent.add(recent)
    w.rebuild_recent_menu()
    dialogs = fake(w)
    with qtbot.captureExceptions() as exceptions:
        for action in w.findChildren(QAction):
            if action.isSeparator() or not action.isEnabled():
                continue
            dialogs.open_answers.append(None)
            dialogs.save_answers.append(None)
            dialogs.confirm_answers.append(False)
            action.trigger()
    assert exceptions == []


def test_view_touch_tracking(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    path = tmp_path / "v.gtree"
    doc = write_tree(path, "A", "b")
    doc.view = ViewState(zoom=1.0, center_x=1e6, center_y=-1e6)  # unreachable centre
    path.write_bytes(BsonCodec().encode(dump_document(doc)))
    raw = path.read_bytes()
    w = files_window(qtbot, data, read_document(path), path)
    w.resize(500, 300)  # layout/clamping changes are not user changes
    w.close()
    assert path.read_bytes() == raw
    # a user scroll counts
    w2 = files_window(qtbot, data, read_document(path), path)
    w2.view.horizontalScrollBar().triggerAction(
        w2.view.horizontalScrollBar().SliderAction.SliderPageStepAdd
    )
    centre = w2.view.view_state().center_x
    w2.close()
    assert read_document(path).view.center_x == pytest.approx(centre, abs=1.0)


@pytest.mark.parametrize("zoom", [9.0, 0.05])
def test_clamped_zoom_file_untouched_on_close(
    qtbot: QtBot, data: Path, tmp_path: Path, zoom: float
) -> None:
    path = tmp_path / "z.gtree"
    doc = write_tree(path, "A")
    doc.view = ViewState(zoom=zoom, center_x=0.0, center_y=0.0)
    path.write_bytes(BsonCodec().encode(dump_document(doc)))
    raw = path.read_bytes()
    w = files_window(qtbot, data, read_document(path), path)
    w.close()
    assert path.read_bytes() == raw


# --------------------------------------------------------------------- M10

PERF_NODES = 2000
PERF_BUDGET_S = 0.050  # CLAUDE.md: <50 ms layout + sync per add at 2,000 nodes
PERF_SAMPLES = 9


def perf_tree(shape: str, names_: list[str], n: int = PERF_NODES) -> tuple[TreeDocument, list[str]]:
    rng = random.Random(10)
    ids = [new_node_id() for _ in range(n)]
    nodes = [Node(id=ids[0], name=names_[0])]
    for i in range(1, n):
        if shape == "wide":
            p = 0
        elif shape == "deep":
            p = i - 1
        elif shape == "balanced":
            p = (i - 1) // 3
        else:
            p = rng.randrange(i)
        nodes.append(Node(id=ids[i], name=names_[i % len(names_)], parent_id=ids[p]))
    by_id = {node.id: node for node in nodes}
    for node in nodes[1:]:
        assert node.parent_id is not None
        by_id[node.parent_id].children.append(node.id)
    return TreeDocument(model=TreeModel.from_nodes(nodes)), ids


@pytest.mark.parametrize("shape", ["wide", "deep", "balanced", "random"])
def test_add_child_at_2000_nodes_within_budget(
    qtbot: QtBot, unicode_names: dict[str, str], shape: str
) -> None:
    """Median of several real pipeline runs (measure, layout, sync incl. the view's
    scene-rect update) per Add Child; the snapshot cost is checked too."""
    doc, ids = perf_tree(shape, [*unicode_names.values(), "Ann", "Bob Smith"])
    scene = TreeScene()
    view = TreeView(scene)
    qtbot.addWidget(view)
    controller = Controller(doc, scene)
    rng = random.Random(4)
    adds: list[float] = []
    dumps: list[float] = []
    for _ in range(PERF_SAMPLES):
        parent = rng.choice(ids)
        t0 = time.perf_counter()
        assert controller.push(AddChildCommand(parent, "new א"))
        adds.append(time.perf_counter() - t0)
        t0 = time.perf_counter()
        dump_document(doc)
        dumps.append(time.perf_counter() - t0)
    assert controller.last_error is None
    assert statistics.median(adds) < PERF_BUDGET_S, f"{shape}: {sorted(adds)}"
    assert statistics.median(dumps) < PERF_BUDGET_S, f"{shape} snapshot: {sorted(dumps)}"
    assert_scene_matches_model(controller)


def test_sync_touches_only_changed_items(controller: Controller) -> None:
    root = controller.document.model.root_id
    a = AddChildCommand(root, "a")
    controller.push(a)
    for i in range(20):
        controller.push(AddChildCommand(a.node_id, f"a{i}"))
    b = AddChildCommand(root, "b")
    controller.push(b)
    scene = controller.scene
    edges_before = {cid: e.points for cid, e in scene.edge_items().items()}
    controller.push(AddChildCommand(b.node_id, "b1"))  # 'a' and its subtree do not move
    unchanged = [cid for cid in controller.document.model.children_of(a.node_id)]
    for cid in unchanged:
        edge = scene.edge_item(cid)
        assert edge is not None and edge.points == edges_before[cid]
    assert_scene_matches_model(controller)
    expected = QRectF()
    for it in scene.node_items().values():
        expected = expected.united(it.boundingRect().translated(it.pos()))
    assert scene.content_rect() == expected


def test_very_deep_tree_in_ui(qtbot: QtBot) -> None:
    n = 4000
    ids = [new_node_id() for _ in range(n)]
    nodes = [Node(id=ids[0], name="r")]
    nodes += [Node(id=ids[i], name=f"n{i}", parent_id=ids[i - 1]) for i in range(1, n)]
    for i in range(n - 1):
        nodes[i].children.append(ids[i + 1])
    w = MainWindow(TreeDocument(model=TreeModel.from_nodes(nodes)))
    qtbot.addWidget(w)
    w.show()
    qtbot.waitExposed(w)
    assert w.controller.last_error is None
    w.view.fit_all()
    leaf = ids[-1]
    assert w.add_child(leaf) is not None
    w.scene.finish_animation()
    assert w.controller.undo()
    assert w.view.grab().width() > 0  # paints without recursion problems
    assert_scene_matches_model(w.controller)


def test_huge_names_render(controller: Controller) -> None:
    root = controller.document.model.root_id
    cfg = controller.config
    for name in ("x" * 20000, "word " * 20000, "م" * 20000 + "\n" * 50):
        assert controller.push(RenameCommand(root, name))
        it = controller.scene.node_item(root)
        assert it is not None
        w, h = it.box_size()
        assert cfg.min_box_w <= w <= cfg.max_box_w and h > cfg.min_box_h
        assert controller.last_error is None
        assert controller.document.model.node(root).name == name


def test_repeated_open_close_cycles_do_not_leak(qtbot: QtBot, data: Path, tmp_path: Path) -> None:
    import threading

    files = []
    for i in range(3):
        f = tmp_path / f"f{i}.gtree"
        write_tree(f, f"F{i}", "c")
        files.append(f)
    baseline = threading.active_count()
    w = files_window(qtbot, data)
    for cycle in range(8):
        for f in files:
            assert w.open_document(f)
            w.add_child(w.controller.document.model.root_id)
            press(w, Qt.Key.Key_Escape)
        assert w.new_document() or fake(w).confirms
        assert threading.active_count() <= baseline + 1, cycle  # one live worker at most
        assert len(w.scene.node_items()) == len(w.controller.document.model)
        assert len(w.scene.edge_items()) == len(w.controller.document.model) - 1
    w.close()
    assert threading.active_count() == baseline
    for f in [*files, data / "untitled.gtree"]:
        assert lock_is_free(f)
        assert not Path(str(f) + ".lock").exists()
        assert len(read_document(f).model) >= 1


TERM_SCRIPT = """
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from gentree import app as gapp

def act():
    (w,) = [x for x in QApplication.topLevelWidgets() if hasattr(x, "controller")]
    w.scene.end_edit()
    w.edit_node(w.controller.document.model.root_id)
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    QApplication.sendEvent(
        w.view, QKeyEvent(QEvent.Type.KeyPress, 0, Qt.KeyboardModifier.NoModifier, "Typed")
    )
    print("ACTED", flush=True)

gapp.create_app([])  # timers need the application to exist
QTimer.singleShot(300, act)
raise SystemExit(gapp.main([]))
"""


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_sigterm_commits_flushes_and_unlocks(tmp_path: Path) -> None:
    import signal as _signal

    data_dir_ = tmp_path / "data"
    src = str(Path(__file__).resolve().parents[2] / "src")
    env = {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONPATH": os.pathsep.join(p for p in (src, os.environ.get("PYTHONPATH", "")) if p),
        "GENTREE_DATA_DIR": str(data_dir_),
    }
    proc = subprocess.Popen(
        [sys.executable, "-c", TERM_SCRIPT],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == b"ACTED"
        proc.send_signal(_signal.SIGTERM)
        _out, err = proc.communicate(timeout=20)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == 0, err.decode(errors="replace")
    assert b"Traceback" not in err
    untitled = data_dir_ / "untitled.gtree"
    assert read_document(untitled).model.root.name == "Typed"  # open edit committed + saved
    assert not Path(str(untitled) + ".lock").exists()
