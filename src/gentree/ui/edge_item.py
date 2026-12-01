"""Orthogonal elbow edge from a parent's bottom-centre to a child's top-centre."""

from __future__ import annotations

from PySide6.QtCore import QPointF
from PySide6.QtGui import QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsPathItem

from gentree.ui import theme

__all__ = ["EdgeItem", "elbow_points"]

EDGE_Z = 0.0  # below nodes (NodeItem uses 1.0)


def elbow_points(start: QPointF, end: QPointF, bus_y: float) -> list[QPointF]:
    """Points of the elbow: down from ``start`` to ``bus_y``, across, down to ``end``."""
    return [start, QPointF(start.x(), bus_y), QPointF(end.x(), bus_y), end]


class EdgeItem(QGraphicsPathItem):
    """Parent-to-child connector; keyed by the child's id."""

    def __init__(self, child_id: str) -> None:
        super().__init__()
        self.child_id = child_id
        self.setZValue(EDGE_Z)
        pen = QPen(theme.edge_color(), theme.EDGE_WIDTH)
        self.setPen(pen)
        self._points: list[QPointF] = []
        self._route: tuple[QPointF, QPointF, float] | None = None
        self._drawn: list[QPointF] = []

    @property
    def points(self) -> list[QPointF]:
        return list(self._points)

    @property
    def drawn_points(self) -> list[QPointF]:
        """The points currently drawn (differ from :attr:`points` only while animating)."""
        return list(self._drawn)

    def set_route(self, start: QPointF, end: QPointF, bus_y: float) -> None:
        """Route from ``start`` (parent bottom-centre) to ``end`` (child top-centre)."""
        self._route = (QPointF(start), QPointF(end), bus_y)
        points = elbow_points(start, end, bus_y)
        if points == self._points and points == self._drawn:
            return
        self._points = points
        self._draw(points)

    def set_visual_offset(self, parent_offset: QPointF, child_offset: QPointF) -> None:
        """Draw the route as if the parent/child boxes were shifted (move animation only)."""
        if self._route is None:
            return
        start, end, bus_y = self._route
        s, e = start + parent_offset, end + child_offset
        self._draw(elbow_points(s, e, max(bus_y + child_offset.y(), s.y())))

    def _draw(self, points: list[QPointF]) -> None:
        if points == self._drawn:
            return
        self._drawn = points
        path = QPainterPath(points[0])
        for p in points[1:]:
            path.lineTo(p)
        self.setPath(path)
