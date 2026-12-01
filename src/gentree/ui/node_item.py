"""Graphics item for one person box: a rounded rectangle plus the name text.

The item measures its own text and reports the box size the layout engine must
use (:meth:`NodeItem.box_size`), computed with
:func:`gentree.core.layout.box_size_for_content`, so scene geometry always
equals what the layout assumed. Text wraps at ``max_box_w - 2 * padding``.
Text direction is detected per paragraph (``Qt.LayoutDirectionAuto``), so
right-to-left names render correctly. The item's local origin is the box's
top-left corner, matching the layout's ``(x, y)`` convention.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QPainter, QPen, QTextOption
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsTextItem,
    QStyleOptionGraphicsItem,
    QWidget,
)

from gentree.core.layout import DEFAULT_CONFIG, LayoutConfig, Size, box_size_for_content
from gentree.ui import theme

__all__ = ["NodeItem"]

NODE_Z = 1.0


class NodeItem(QGraphicsItem):
    """Rounded box (radius 8) with a wrapped, auto-direction name label."""

    def __init__(
        self,
        node_id: str,
        name: str = "",
        is_root: bool = False,
        config: LayoutConfig = DEFAULT_CONFIG,
    ) -> None:
        super().__init__()
        self.node_id = node_id
        self._config = config
        self._is_root = is_root
        self._name: str | None = None
        self._size: Size = (config.min_box_w, config.min_box_h)
        self.setZValue(NODE_Z)
        self._text = QGraphicsTextItem(self)
        self._text.setFont(theme.node_font())
        self._text.setDefaultTextColor(theme.node_text())
        option = QTextOption()
        option.setTextDirection(Qt.LayoutDirection.LayoutDirectionAuto)
        option.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self._text.document().setDefaultTextOption(option)
        self._text.document().setDocumentMargin(0)
        self.set_label(name)

    # ------------------------------------------------------------- content
    @property
    def label(self) -> str:
        return self._name or ""

    @property
    def is_root(self) -> bool:
        return self._is_root

    @property
    def text_item(self) -> QGraphicsTextItem:
        return self._text

    def set_root(self, is_root: bool) -> None:
        if is_root != self._is_root:
            self._is_root = is_root
            self.update()

    def set_label(self, name: str) -> bool:
        """Set the displayed name and re-measure. Returns True if the size changed."""
        if name == self._name:
            return False
        self._name = name
        return self._measure()

    def box_size(self) -> Size:
        """Box size to feed the layout (already clamped)."""
        return self._size

    def _measure(self) -> bool:
        cfg = self._config
        doc = self._text.document()
        self._text.setPlainText(self.label)
        max_text_w = cfg.max_box_w - 2 * cfg.padding
        doc.setTextWidth(-1)
        # Round up so laying out at the box's inner width never wraps further.
        natural_w = float(math.ceil(doc.idealWidth()))
        if natural_w > max_text_w:
            doc.setTextWidth(max_text_w)
            natural_w = min(float(math.ceil(doc.idealWidth())), max_text_w)
        content_h = doc.size().height()
        size = box_size_for_content(natural_w, content_h, cfg)
        # Lay the text out across the box's inner width so centring works, then
        # centre the block vertically.
        doc.setTextWidth(size[0] - 2 * cfg.padding)
        self._text.setPos(cfg.padding, (size[1] - doc.size().height()) / 2)
        changed = size != self._size
        if changed:
            self.prepareGeometryChange()
            self._size = size
        self.update()
        return changed

    # ------------------------------------------------------------ geometry
    def box_rect(self) -> QRectF:
        """The box in item coordinates (origin = top-left)."""
        return QRectF(0.0, 0.0, self._size[0], self._size[1])

    def boundingRect(self) -> QRectF:  # noqa: N802 - Qt override
        half = max(theme.NODE_BORDER_WIDTH, theme.ROOT_BORDER_WIDTH) / 2
        return self.box_rect().adjusted(-half, -half, half, half)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionGraphicsItem,
        widget: QWidget | None = None,
    ) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(self.border_pen())
        painter.setBrush(QBrush(theme.node_fill()))
        r = theme.NODE_CORNER_RADIUS
        painter.drawRoundedRect(self.box_rect(), r, r)

    def border_pen(self) -> QPen:
        """The pen used for the border (exposed for tests)."""
        if self._is_root:
            return QPen(theme.root_border(), theme.ROOT_BORDER_WIDTH)
        return QPen(theme.node_border(), theme.NODE_BORDER_WIDTH)
