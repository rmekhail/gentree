"""``QGraphicsScene`` that mirrors the model: one :class:`NodeItem` per node and
one :class:`EdgeItem` per parent/child link.

The scene never mutates the model. It is driven only by the controller's
pipeline in two steps:

1. :meth:`TreeScene.measure` creates/updates node items for the model's names
   and returns each box size (input for the layout engine);
2. :meth:`TreeScene.sync` places the items at the layout's positions, routes
   the edges and drops items for nodes that no longer exist.

Item positions (``pos()``) are always the layout's final positions as soon as
``sync`` returns. When a sync runs inside :meth:`TreeScene.animate_moves`
(used for Add Child), nodes that moved are additionally drawn with a cosmetic
translation that decays from their old place to zero over 150 ms; edges follow
the drawn boxes. The animation never changes ``pos()``, the model or the
routes reported by :attr:`EdgeItem.points`.

User requests coming from node buttons are re-emitted as the
:attr:`TreeScene.add_child_requested` / :attr:`TreeScene.edit_requested`
signals; the scene itself never mutates the model.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Final

from PySide6.QtCore import QEasingCurve, QObject, QPointF, QRectF, QVariantAnimation, Signal
from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import QGraphicsScene

from gentree.core.layout import DEFAULT_CONFIG, LayoutConfig, Position, Size
from gentree.core.model import TreeModel
from gentree.ui.edge_item import EdgeItem
from gentree.ui.node_item import NodeItem

__all__ = ["MOVE_ANIMATION_MS", "TreeScene"]

MOVE_ANIMATION_MS: Final = 150


class TreeScene(QGraphicsScene):
    """Scene holding the tree's node and edge items."""

    synced = Signal()
    """Emitted at the end of every :meth:`sync`."""

    add_child_requested = Signal(str)
    """A node's **+ Child** button was clicked (argument: the parent's id)."""

    edit_requested = Signal(str)
    """A node's **Edit** button was clicked (argument: the node's id)."""

    rename_requested = Signal(str, str)
    """An edit was committed with a changed name (arguments: node id, new name)."""

    editing_changed = Signal()
    """A node entered or left edit mode, or the text being edited changed."""

    def __init__(self, config: LayoutConfig = DEFAULT_CONFIG, parent: QObject | None = None):
        super().__init__(parent)
        self._config = config
        self._nodes: dict[str, NodeItem] = {}
        self._edges: dict[str, EdgeItem] = {}
        self._edge_parent: dict[str, str] = {}
        self._placed: set[str] = set()
        self._editing: str | None = None
        self._edited_document: QTextDocument | None = None
        self.animations_enabled = True
        self._animate_next = False
        self._offsets: dict[str, QPointF] = {}
        self._animation = QVariantAnimation(self)
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setDuration(MOVE_ANIMATION_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._on_animation_step)
        self._animation.finished.connect(self._on_animation_finished)

    @property
    def config(self) -> LayoutConfig:
        return self._config

    # -------------------------------------------------------------- queries
    def node_item(self, node_id: str) -> NodeItem | None:
        return self._nodes.get(node_id)

    def edge_item(self, child_id: str) -> EdgeItem | None:
        return self._edges.get(child_id)

    def node_items(self) -> dict[str, NodeItem]:
        return dict(self._nodes)

    def edge_items(self) -> dict[str, EdgeItem]:
        return dict(self._edges)

    def content_rect(self) -> QRectF:
        """Bounding rectangle of all node boxes at their final positions (scene coordinates).

        Edges always lie within this rectangle. Hover buttons and the cosmetic
        move animation are not included.
        """
        rect = QRectF()
        for item in self._nodes.values():
            rect = rect.united(item.boundingRect().translated(item.pos()))
        return rect

    # ------------------------------------------------------- node requests
    def request_add_child(self, node_id: str) -> None:
        self.add_child_requested.emit(node_id)

    def request_edit(self, node_id: str) -> None:
        self.edit_requested.emit(node_id)

    def request_commit(self, node_id: str) -> None:
        if node_id == self._editing:
            self.commit_edit()

    def request_cancel(self, node_id: str) -> None:
        if node_id == self._editing:
            self.end_edit()

    # ----------------------------------------------------------- selection
    def selected_node_id(self) -> str | None:
        """The id of the selected node if exactly one node is selected, else None."""
        selected = [it for it in self.selectedItems() if isinstance(it, NodeItem)]
        return selected[0].node_id if len(selected) == 1 else None

    def select_node(self, node_id: str) -> None:
        """Make ``node_id`` the only selected node."""
        item = self._nodes.get(node_id)
        if item is None:
            return
        self.clearSelection()
        item.setSelected(True)

    # ----------------------------------------------------------- edit mode
    @property
    def editing_node_id(self) -> str | None:
        return self._editing

    def begin_edit(self, node_id: str) -> bool:
        """Put ``node_id`` into edit mode, committing any other edit first. False if unknown."""
        item = self._nodes.get(node_id)
        if item is None:
            return False
        if self._editing is not None and self._editing != node_id:
            self.commit_edit()
        if self._editing == node_id:
            return True  # already editing this node
        self._editing = node_id
        item.begin_edit()
        self._edited_document = item.text_item.document()
        self._edited_document.contentsChanged.connect(self.editing_changed)
        self.editing_changed.emit()
        return True

    def edit_has_changes(self) -> bool:
        """True if the node being edited would be renamed by committing now."""
        if self._editing is None:
            return False
        item = self._nodes.get(self._editing)
        return item is not None and item.edited_text() != item.label

    def commit_edit(self) -> None:
        """Leave edit mode; emit :attr:`rename_requested` if the name was changed.

        The scene does not rename anything itself: the receiver pushes the
        rename through the controller, whose pipeline then shows the new name.
        """
        if self._editing is None:
            return
        nid = self._editing
        item = self._nodes.get(nid)
        if item is None:
            self._editing = None
            self._disconnect_edited_document()
            return
        text = item.edited_text()
        self.end_edit()
        if text != item.label:
            self.rename_requested.emit(nid, text)

    def end_edit(self) -> None:
        """Leave edit mode without committing (cancel): the model's name is shown again."""
        if self._editing is None:
            return
        item = self._nodes.get(self._editing)
        self._editing = None
        self._disconnect_edited_document()
        if item is not None:
            item.end_edit()
        self.editing_changed.emit()

    def _disconnect_edited_document(self) -> None:
        if self._edited_document is not None:
            self._edited_document.contentsChanged.disconnect(self.editing_changed)
            self._edited_document = None

    # ----------------------------------------------------------- animation
    @contextmanager
    def animate_moves(self) -> Iterator[None]:
        """Animate node moves caused by syncs run inside this block (if enabled)."""
        self._animate_next = True
        try:
            yield
        finally:
            self._animate_next = False

    def is_animating(self) -> bool:
        return bool(self._offsets)

    @property
    def animation(self) -> QVariantAnimation:
        return self._animation

    def finish_animation(self) -> None:
        """Jump to the end of a running move animation."""
        if self._animation.state() != QVariantAnimation.State.Stopped:
            self._animation.stop()
        self._apply_offsets(0.0)
        self._offsets.clear()

    def _visual_pos(self, nid: str, item: NodeItem) -> QPointF:
        offset = self._offsets.get(nid)
        pos = item.pos()
        if offset is None or self._animation.state() == QVariantAnimation.State.Stopped:
            return pos
        return pos + offset * (1.0 - float(self._animation.currentValue()))

    def _on_animation_step(self, value: object) -> None:
        if self._offsets:
            self._apply_offsets(1.0 - float(value))  # type: ignore[arg-type]

    def _on_animation_finished(self) -> None:
        self._apply_offsets(0.0)
        self._offsets.clear()

    def _apply_offsets(self, factor: float) -> None:
        moved = set(self._offsets)
        for nid in moved:
            item = self._nodes.get(nid)
            if item is not None:
                off = self._offsets[nid] * factor
                item.set_visual_offset(off.x(), off.y())
        for cid, edge in self._edges.items():
            pid = self._edge_parent.get(cid)
            if cid not in moved and pid not in moved:
                continue
            po = self._offsets.get(pid, QPointF()) * factor if pid is not None else QPointF()
            co = self._offsets.get(cid, QPointF()) * factor
            edge.set_visual_offset(po, co)

    # ------------------------------------------------------------- pipeline
    def measure(self, model: TreeModel) -> dict[str, Size]:
        """Ensure a node item exists for every node with its current name; return box sizes."""
        sizes: dict[str, Size] = {}
        root_id = model.root_id
        for node in model.nodes():
            item = self._nodes.get(node.id)
            if item is None:
                item = NodeItem(node.id, node.name, node.id == root_id, self._config, host=self)
                self._nodes[node.id] = item
                self.addItem(item)
            else:
                item.set_label(node.name)
                item.set_root(node.id == root_id)
            sizes[node.id] = item.box_size()
        return sizes

    def sync(self, model: TreeModel, positions: Mapping[str, Position]) -> None:
        """Place items at ``positions`` (box top-left), route edges, drop stale items.

        :meth:`measure` must have been called for the same model state.
        """
        animate = self._animate_next and self.animations_enabled
        # Where each existing node is drawn right now (for a smooth hand-over).
        # Items created by ``measure`` for new nodes have never been placed: they
        # appear directly at their final position.
        before: dict[str, QPointF] = {}
        if animate:
            before = {
                nid: self._visual_pos(nid, it)
                for nid, it in self._nodes.items()
                if nid in self._placed
            }
        self.finish_animation()

        live = set(positions)
        for nid in [n for n in self._nodes if n not in live]:
            if nid == self._editing:
                self._editing = None
                self._disconnect_edited_document()
            self.removeItem(self._nodes.pop(nid))
        for cid in [c for c in self._edges if c not in live]:
            self._edge_parent.pop(cid, None)
            self.removeItem(self._edges.pop(cid))

        for nid, (x, y) in positions.items():
            self._nodes[nid].setPos(x, y)
        self._placed = live

        half_gap = self._config.v_gap / 2
        for node in model.nodes():
            if node.parent_id is None:
                continue
            parent_item = self._nodes[node.parent_id]
            child_item = self._nodes[node.id]
            p_rect = parent_item.box_rect().translated(parent_item.pos())
            c_rect = child_item.box_rect().translated(child_item.pos())
            start = QPointF(p_rect.center().x(), p_rect.bottom())
            end = QPointF(c_rect.center().x(), c_rect.top())
            # Rows are top-aligned and spaced by v_gap below the tallest box, so the
            # bus line half a gap above the child row never crosses a box.
            bus_y = max(end.y() - half_gap, start.y())
            edge = self._edges.get(node.id)
            if edge is None:
                edge = EdgeItem(node.id)
                self._edges[node.id] = edge
                self.addItem(edge)
            self._edge_parent[node.id] = node.parent_id
            edge.set_route(start, end, bus_y)

        if animate:
            for nid, old in before.items():
                item = self._nodes.get(nid)
                if item is not None and item.pos() != old:
                    self._offsets[nid] = old - item.pos()
            if self._offsets:
                self._apply_offsets(1.0)
                self._animation.start()

        self.setSceneRect(self.content_rect())
        self.synced.emit()
