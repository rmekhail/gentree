"""End-to-end UI workflow tests (offscreen)."""

from __future__ import annotations

import os
import random
import subprocess
import sys
from pathlib import Path

import pytest
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from gentree.controller import Controller
from gentree.core.commands import AddChildCommand, RenameCommand
from gentree.core.layout import clamp_size, compute
from gentree.core.schema import TreeDocument, ViewState
from gentree.ui.main_window import MainWindow
from gentree.ui.node_item import NodeItem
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
