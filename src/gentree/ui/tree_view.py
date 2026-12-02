"""``QGraphicsView`` with zoom (Ctrl+wheel, 0.2x to 3x), pan (middle mouse or
Space+left drag) and Fit (Ctrl+0, wired by the main window).

Keyboard: Tab emits :attr:`TreeView.add_child_key` (the main window adds a
child to the selected node); when no box is being edited, F2 or Enter emits
:attr:`TreeView.edit_key` (edit the selected node) and Esc clears the
selection. While a box is edited those keys go to its editor. The view only
changes the viewport; it never touches the model.
"""

from __future__ import annotations

import math
from typing import Final

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QFocusEvent,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import QGraphicsView, QWidget

from gentree.core.schema import ViewState
from gentree.ui import theme
from gentree.ui.tree_scene import TreeScene

__all__ = ["MAX_ZOOM", "MIN_ZOOM", "TreeView", "clamp_zoom"]

MIN_ZOOM: Final = 0.2
MAX_ZOOM: Final = 3.0
WHEEL_ZOOM_STEP: Final = 1.15  # per 120 angle-delta units (one wheel notch)
FIT_MARGIN: Final = 24.0  # scene units around the content when fitting
MAX_FIT_ZOOM: Final = 1.0  # Fit never magnifies small trees beyond 100 %
ENSURE_VISIBLE_MARGIN: Final = 24  # viewport pixels kept around a node scrolled into view


def clamp_zoom(zoom: float) -> float:
    """Clamp a zoom factor to [MIN_ZOOM, MAX_ZOOM]; non-finite or non-positive -> 1.0."""
    if not math.isfinite(zoom) or zoom <= 0:
        return 1.0
    return min(max(zoom, MIN_ZOOM), MAX_ZOOM)


class TreeView(QGraphicsView):
    """Viewport onto a :class:`TreeScene`."""

    add_child_key = Signal()
    """Tab was pressed (add a child to the selected node)."""

    view_changed_by_user = Signal()
    """The user zoomed, panned, scrolled or fitted (not programmatic restores)."""

    edit_key = Signal()
    """F2 or Enter was pressed while nothing is edited (edit the selected node)."""

    def __init__(self, scene: TreeScene, parent: QWidget | None = None) -> None:
        super().__init__(scene, parent)
        self._tree_scene = scene
        self._space_down = False
        self._pan_anchor: QPoint | None = None
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        self.setBackgroundBrush(theme.view_background())
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.SmartViewportUpdate)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        scene.synced.connect(self._update_scene_rect)
        for bar in (self.horizontalScrollBar(), self.verticalScrollBar()):
            bar.actionTriggered.connect(lambda _action: self.view_changed_by_user.emit())
        self._update_scene_rect()

    @property
    def tree_scene(self) -> TreeScene:
        return self._tree_scene

    # ----------------------------------------------------------------- zoom
    def zoom(self) -> float:
        return float(self.transform().m11())

    def set_zoom(self, zoom: float, anchor: QPointF | None = None) -> float:
        """Set the zoom factor (clamped). ``anchor`` is a scene point kept under its
        viewport position; default is the viewport centre. Returns the applied zoom."""
        target = clamp_zoom(zoom)
        vp_center = QPointF(self.viewport().rect().center())
        if anchor is None:
            anchor = self.mapToScene(vp_center.toPoint())
        anchor_vp = QPointF(self.mapFromScene(anchor))
        self.resetTransform()
        self.scale(target, target)
        self._update_scene_rect()
        # Keep the anchor under the same viewport position.
        offset = (anchor_vp - vp_center) / target
        self.centerOn(anchor - offset)
        self.view_changed_by_user.emit()
        return target

    def zoom_by(self, factor: float, anchor: QPointF | None = None) -> float:
        return self.set_zoom(self.zoom() * factor, anchor)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802 - Qt override
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            steps = event.angleDelta().y() / 120.0
            if steps:
                anchor = self.mapToScene(event.position().toPoint())
                self.zoom_by(WHEEL_ZOOM_STEP**steps, anchor)
            event.accept()
            return
        super().wheelEvent(event)

    def fit_all(self) -> None:
        """Fit the whole tree in the viewport (zoom clamped to [0.2, 1.0])."""
        content = self._tree_scene.content_rect()
        if content.isEmpty():
            return
        content = content.adjusted(-FIT_MARGIN, -FIT_MARGIN, FIT_MARGIN, FIT_MARGIN)
        vp = self.viewport().rect()
        if vp.width() <= 0 or vp.height() <= 0:
            return
        zoom = min(vp.width() / content.width(), vp.height() / content.height())
        zoom = max(MIN_ZOOM, min(zoom, MAX_FIT_ZOOM))
        self.resetTransform()
        self.scale(zoom, zoom)
        self._update_scene_rect()
        self.centerOn(content.center())
        self.view_changed_by_user.emit()

    # ------------------------------------------------------------ view state
    def apply_view_state(self, state: ViewState) -> None:
        """Restore a saved viewport (zoom clamped to [0.2, 3])."""
        self.resetTransform()
        z = clamp_zoom(state.zoom)
        self.scale(z, z)
        self._update_scene_rect()
        self.centerOn(QPointF(state.center_x, state.center_y))

    def view_state(self) -> ViewState:
        center = self.mapToScene(self.viewport().rect().center())
        return ViewState(zoom=self.zoom(), center_x=center.x(), center_y=center.y())

    # ---------------------------------------------------------- auto-scroll
    def ensure_node_visible(self, node_id: str) -> None:
        """Scroll (without zooming) so the node's box is inside the viewport."""
        item = self._tree_scene.node_item(node_id)
        if item is None:
            return
        rect = item.box_rect().translated(item.pos())  # final position, not the animation
        self.ensureVisible(rect, ENSURE_VISIBLE_MARGIN, ENSURE_VISIBLE_MARGIN)

    # ------------------------------------------------------------ keyboard
    def event(self, event: QEvent) -> bool:
        # Tab would normally move widget focus (or reach an editing text item);
        # here it is the Add Child shortcut.
        if (
            event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and event.key() == Qt.Key.Key_Tab
            and not (event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier)
        ):
            event.accept()
            self.add_child_key.emit()
            return True
        return super().event(event)

    # ------------------------------------------------------------------ pan
    def is_panning(self) -> bool:
        return self._pan_anchor is not None

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt override
        plain = not (event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier)
        if self._tree_scene.editing_node_id is None and plain:
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self._tree_scene.clearSelection()
                event.accept()
                return
            if key in (Qt.Key.Key_F2, Qt.Key.Key_Return, Qt.Key.Key_Enter):
                event.accept()
                self.edit_key.emit()
                return
        # While a name is being edited, Space is text: it goes to the editor.
        if (
            event.key() == Qt.Key.Key_Space
            and not event.isAutoRepeat()
            and self._tree_scene.editing_node_id is None
        ):
            self._space_down = True
            if self._pan_anchor is None:
                self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt override
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            # Always disarm, even while editing (Space may have been pressed before
            # the edit started), so no stale pan state is left behind.
            self._space_down = False
            if self._pan_anchor is None:
                self.viewport().unsetCursor()
            if self._tree_scene.editing_node_id is not None:
                super().keyReleaseEvent(event)
                return
            event.accept()
            return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:  # noqa: N802 - Qt override
        self._space_down = False
        self._end_pan()
        super().focusOutEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        button = event.button()
        if button == Qt.MouseButton.MiddleButton or (
            button == Qt.MouseButton.LeftButton
            and self._space_down
            and self._tree_scene.editing_node_id is None
        ):
            self._pan_anchor = event.position().toPoint()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        if self._pan_anchor is not None:
            pos = event.position().toPoint()
            delta = pos - self._pan_anchor
            self._pan_anchor = pos
            h, v = self.horizontalScrollBar(), self.verticalScrollBar()
            h.setValue(h.value() - delta.x())
            v.setValue(v.value() - delta.y())
            self.view_changed_by_user.emit()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt override
        if self._pan_anchor is not None and event.button() in (
            Qt.MouseButton.MiddleButton,
            Qt.MouseButton.LeftButton,
        ):
            self._end_pan()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _end_pan(self) -> None:
        self._pan_anchor = None
        if self._space_down:
            self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.viewport().unsetCursor()

    # --------------------------------------------------------- scene extent
    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._update_scene_rect()

    def _update_scene_rect(self) -> None:
        """Let the user pan up to one viewport beyond the content on every side."""
        content = self._tree_scene.content_rect()
        z = self.zoom() or 1.0
        vp = self.viewport().rect()
        mx, my = vp.width() / z, vp.height() / z
        self.setSceneRect(QRectF(content).adjusted(-mx, -my, mx, my))
