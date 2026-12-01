"""``QGraphicsScene`` that mirrors the model: one :class:`NodeItem` per node and
one :class:`EdgeItem` per parent/child link.

The scene never mutates the model. It is driven only by the controller's
pipeline in two steps:

1. :meth:`TreeScene.measure` creates/updates node items for the model's names
   and returns each box size (input for the layout engine);
2. :meth:`TreeScene.sync` places the items at the layout's positions, routes
   the edges and drops items for nodes that no longer exist.
"""

from __future__ import annotations

from collections.abc import Mapping

from PySide6.QtCore import QObject, QPointF, QRectF, Signal
from PySide6.QtWidgets import QGraphicsScene

from gentree.core.layout import DEFAULT_CONFIG, LayoutConfig, Position, Size
from gentree.core.model import TreeModel
from gentree.ui.edge_item import EdgeItem
from gentree.ui.node_item import NodeItem

__all__ = ["TreeScene"]


class TreeScene(QGraphicsScene):
    """Scene holding the tree's node and edge items."""

    synced = Signal()
    """Emitted at the end of every :meth:`sync`."""

    def __init__(self, config: LayoutConfig = DEFAULT_CONFIG, parent: QObject | None = None):
        super().__init__(parent)
        self._config = config
        self._nodes: dict[str, NodeItem] = {}
        self._edges: dict[str, EdgeItem] = {}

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
        """Bounding rectangle of all tree items (scene coordinates)."""
        return self.itemsBoundingRect()

    # ------------------------------------------------------------- pipeline
    def measure(self, model: TreeModel) -> dict[str, Size]:
        """Ensure a node item exists for every node with its current name; return box sizes."""
        sizes: dict[str, Size] = {}
        root_id = model.root_id
        for node in model.nodes():
            item = self._nodes.get(node.id)
            if item is None:
                item = NodeItem(node.id, node.name, node.id == root_id, self._config)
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
        live = set(positions)
        for nid in [n for n in self._nodes if n not in live]:
            self.removeItem(self._nodes.pop(nid))
        for cid in [c for c in self._edges if c not in live]:
            self.removeItem(self._edges.pop(cid))

        for nid, (x, y) in positions.items():
            self._nodes[nid].setPos(x, y)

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
            edge.set_route(start, end, bus_y)

        self.setSceneRect(self.itemsBoundingRect())
        self.synced.emit()
