"""Graphics item for one person box: a rounded rectangle plus the name text.

The item measures its own text and reports the box size the layout engine must
use (:meth:`NodeItem.box_size`), computed with
:func:`gentree.core.layout.box_size_for_content`, so scene geometry always
equals what the layout assumed. Text wraps at ``max_box_w - 2 * padding``.
Text direction is detected per paragraph (``Qt.LayoutDirectionAuto``), so
right-to-left names render correctly. The item's local origin is the box's
top-left corner, matching the layout's ``(x, y)`` convention.

Hovering a box shows a :class:`HoverOverlay` child item with two buttons,
**+ Child** (centred below the box) and **Edit** (on the top-right corner).
The overlay is created lazily on first hover and hidden 150 ms after the
pointer leaves the box and its buttons. Buttons ignore the view's zoom
(``ItemIgnoresTransformations``), so they keep a constant on-screen size.

The label is a :class:`NameEditor`. In edit mode, Enter or focus loss asks the
host to commit, Shift+Enter inserts a newline and Esc asks it to cancel.
Clicks and edit requests are forwarded to the item's :class:`NodeHost` (the
scene); the item itself never touches the model.
"""

from __future__ import annotations

import math
from typing import Final, Protocol

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QFocusEvent,
    QFontMetricsF,
    QKeyEvent,
    QKeySequence,
    QPainter,
    QPen,
    QTextCursor,
    QTextDocument,
    QTextOption,
    QTransform,
)
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsObject,
    QGraphicsSceneHoverEvent,
    QGraphicsSceneMouseEvent,
    QGraphicsTextItem,
    QStyleOptionGraphicsItem,
    QWidget,
)

from gentree.core.layout import DEFAULT_CONFIG, LayoutConfig, Size, box_size_for_content
from gentree.ui import theme

__all__ = [
    "HOVER_HIDE_DELAY_MS",
    "NODE_BOUNDING_MARGIN",
    "HoverOverlay",
    "NameEditor",
    "NodeHost",
    "NodeItem",
    "OverlayButton",
    "editor_text",
]

NODE_Z: Final = 1.0
# Half the widest border pen: how far a box's drawing extends past its rectangle.
NODE_BOUNDING_MARGIN: Final = (
    max(theme.NODE_BORDER_WIDTH, theme.ROOT_BORDER_WIDTH, theme.SELECTION_BORDER_WIDTH) / 2
)
HOVER_Z: Final = 2.0  # a hovered node (and its overlay) is drawn above its neighbours
HOVER_HIDE_DELAY_MS: Final = 150
ADD_CHILD_LABEL: Final = "+ Child"
EDIT_LABEL: Final = "Edit"
PARAGRAPH_SEPARATOR: Final = "\u2029"  # QTextDocument's block separator in raw text


class NodeHost(Protocol):
    """Receiver of a node's button actions (implemented by the scene)."""

    def request_add_child(self, node_id: str) -> None: ...

    def request_edit(self, node_id: str) -> None: ...

    def request_commit(self, node_id: str) -> None: ...

    def request_cancel(self, node_id: str) -> None: ...


class OverlayButton(QGraphicsObject):
    """A small rounded push button drawn at a constant on-screen size.

    Its local coordinates are device pixels (``ItemIgnoresTransformations``);
    :meth:`set_geometry` places the button rectangle relative to its anchor
    point (the item's position).
    """

    clicked = Signal()

    def __init__(self, text: str, parent: QGraphicsItem | None = None) -> None:
        super().__init__(parent)
        self._label = text
        self._hovered = False
        self._press_screen_rect: QRectF | None = None
        metrics = QFontMetricsF(theme.button_font())
        width = math.ceil(metrics.horizontalAdvance(text)) + 2 * theme.BUTTON_H_PADDING
        self._rect = QRectF(0.0, 0.0, float(width), theme.BUTTON_HEIGHT)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setAcceptHoverEvents(True)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    @property
    def label(self) -> str:
        return self._label

    @property
    def is_hovered(self) -> bool:
        return self._hovered

    def button_size(self) -> tuple[float, float]:
        return self._rect.width(), self._rect.height()

    def button_rect(self) -> QRectF:
        """The button rectangle in local (device-pixel) coordinates."""
        return QRectF(self._rect)

    def set_geometry(self, rect: QRectF) -> None:
        if rect != self._rect:
            self.prepareGeometryChange()
            self._rect = QRectF(rect)

    def boundingRect(self) -> QRectF:  # noqa: N802 - Qt override
        half = theme.BUTTON_BORDER_WIDTH / 2
        return self._rect.adjusted(-half, -half, half, half)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionGraphicsItem,
        widget: QWidget | None = None,
    ) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(theme.button_border(), theme.BUTTON_BORDER_WIDTH))
        painter.setBrush(QBrush(theme.button_fill(self._hovered)))
        r = theme.BUTTON_CORNER_RADIUS
        painter.drawRoundedRect(self._rect, r, r)
        painter.setFont(theme.button_font())
        painter.setPen(QPen(theme.button_text()))
        painter.drawText(self._rect, int(Qt.AlignmentFlag.AlignCenter), self._label)

    def hoverEnterEvent(self, event: QGraphicsSceneHoverEvent) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event: QGraphicsSceneHoverEvent) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().hoverLeaveEvent(event)

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            # Latch the button's on-screen rectangle at press time (local units are
            # device pixels). Qt hit-tests the press before giving focus away, so
            # the press may commit an edit whose relayout moves this button before
            # the press even arrives here; in that case the rectangle is centred
            # on the press point. The release is tested against this latched
            # rectangle, so the click still counts exactly once.
            screen = event.screenPos().toPointF()
            rect = self._rect.translated(screen - event.pos())
            if not rect.contains(screen):
                rect.moveCenter(screen)
            self._press_screen_rect = rect
            event.accept()  # become the mouse grabber so we get the release
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:  # noqa: N802
        pressed, self._press_screen_rect = self._press_screen_rect, None
        if (
            pressed is not None
            and event.button() == Qt.MouseButton.LeftButton
            and pressed.contains(event.screenPos().toPointF())
        ):
            event.accept()
            self.clicked.emit()
            return
        super().mouseReleaseEvent(event)


class HoverOverlay(QGraphicsObject):
    """Child of a :class:`NodeItem` holding its **+ Child** and **Edit** buttons."""

    def __init__(self, node: NodeItem) -> None:
        super().__init__(node)
        self._node = node
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemHasNoContents, True)
        self.add_button = OverlayButton(ADD_CHILD_LABEL, self)
        self.edit_button = OverlayButton(EDIT_LABEL, self)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(HOVER_HIDE_DELAY_MS)
        self._hide_timer.timeout.connect(self.hide_now)
        self.add_button.clicked.connect(node.on_add_child_clicked)
        self.edit_button.clicked.connect(node.on_edit_clicked)
        self.setVisible(False)
        self.place(node.box_size())

    @property
    def hide_timer(self) -> QTimer:
        return self._hide_timer

    def place(self, size: Size) -> None:
        """Anchor the buttons to a box of ``size`` (item coordinates of the node)."""
        w, h = size
        bw, bh = self.add_button.button_size()
        # + Child: centred under the box, a small gap below its bottom edge.
        self.add_button.setPos(w / 2, h)
        self.add_button.set_geometry(QRectF(-bw / 2, theme.BUTTON_GAP, bw, bh))
        # Edit: centred on the box's top-right corner.
        ew, eh = self.edit_button.button_size()
        self.edit_button.setPos(w, 0.0)
        self.edit_button.set_geometry(QRectF(-ew / 2, -eh / 2, ew, eh))

    def boundingRect(self) -> QRectF:  # noqa: N802 - Qt override
        return QRectF()

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionGraphicsItem,
        widget: QWidget | None = None,
    ) -> None:
        pass

    def show_now(self) -> None:
        self._hide_timer.stop()
        self.setVisible(True)

    def schedule_hide(self) -> None:
        if self.isVisible():
            self._hide_timer.start()

    def hide_now(self) -> None:
        self._hide_timer.stop()
        self.setVisible(False)
        self._node.on_overlay_hidden()


def editor_text(document: QTextDocument) -> str:
    """The plain text of an edited label: paragraph breaks become ``\n``.

    Unlike ``toPlainText`` this keeps every other character verbatim (no-break
    spaces, U+2028 line separators).
    """
    return document.toRawText().replace(PARAGRAPH_SEPARATOR, "\n")


REDO_ALT_SHORTCUT: Final = "Ctrl+Y"


def is_history_shortcut(event: QKeyEvent) -> bool:
    """True for the application's Undo/Redo key combinations."""
    return (
        event.matches(QKeySequence.StandardKey.Undo)
        or event.matches(QKeySequence.StandardKey.Redo)
        or QKeySequence(event.keyCombination()) == QKeySequence(REDO_ALT_SHORTCUT)
    )


class NameEditor(QGraphicsTextItem):
    """The label of a :class:`NodeItem`, which doubles as its in-place editor.

    While editable: Enter commits, Shift+Enter inserts a newline, Esc cancels and
    losing focus commits. The editor only
    reports these to its node; it never touches the model.

    Any focus loss commits, including switching windows or opening a popup.
    """

    def __init__(self, node: NodeItem) -> None:
        super().__init__(node)
        self._node = node

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt override
        if not self._node.is_editing:
            super().keyPressEvent(event)
            return
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.textCursor().insertText("\n")
            else:
                self._node.on_editor_commit()
            event.accept()
            return
        if key == Qt.Key.Key_Escape:
            self._node.on_editor_cancel()
            event.accept()
            return
        super().keyPressEvent(event)

    def sceneEvent(self, event: QEvent) -> bool:  # noqa: N802 - Qt override
        # Let the window's Undo/Redo shortcuts fire while editing (they commit the
        # edit first) instead of the text editor's own per-keystroke undo.
        if (
            event.type() == QEvent.Type.ShortcutOverride
            and isinstance(event, QKeyEvent)
            and is_history_shortcut(event)
        ):
            event.ignore()
            return True
        return super().sceneEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:  # noqa: N802 - Qt override
        super().focusOutEvent(event)
        # Any focus loss commits, including window deactivation and popups.
        if self._node.is_editing:
            self._node.on_editor_commit()


class NodeItem(QGraphicsItem):
    """Rounded box (radius 8) with a wrapped, auto-direction name label.

    Selectable (single click); shows a hover overlay; can be put into edit mode
    with :meth:`begin_edit` (M5 hook: commit/cancel semantics are M6).
    """

    def __init__(
        self,
        node_id: str,
        name: str = "",
        is_root: bool = False,
        config: LayoutConfig = DEFAULT_CONFIG,
        host: NodeHost | None = None,
    ) -> None:
        super().__init__()
        self.node_id = node_id
        self._config = config
        self._is_root = is_root
        self._host = host
        self._name: str | None = None
        self._size: Size = (config.min_box_w, config.min_box_h)
        self._overlay: HoverOverlay | None = None
        self._editing = False
        self._edit_start_text = ""
        self.setZValue(NODE_Z)
        self.setAcceptHoverEvents(True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self._text = NameEditor(self)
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
        # One layout at the maximum text width: lines that fit are not wrapped, so
        # idealWidth() is the natural width of the widest line (capped at the
        # maximum). Never laying out unbounded keeps huge names fast. Round up so
        # laying out at the box's inner width never wraps further.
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
            if self._overlay is not None:
                self._overlay.place(size)
        self.update()
        return changed

    def set_visual_offset(self, dx: float, dy: float) -> None:
        """Cosmetic drawing offset used by the move animation; ``pos()`` is unaffected."""
        if dx == 0.0 and dy == 0.0:
            if not self.transform().isIdentity():
                self.setTransform(QTransform())
        else:
            self.setTransform(QTransform.fromTranslate(dx, dy))

    def visual_offset(self) -> tuple[float, float]:
        t = self.transform()
        return t.dx(), t.dy()

    # --------------------------------------------------------------- hover
    @property
    def overlay(self) -> HoverOverlay | None:
        """The hover overlay, or None if this node was never hovered."""
        return self._overlay

    def overlay_visible(self) -> bool:
        return self._overlay is not None and self._overlay.isVisible()

    def ensure_overlay(self) -> HoverOverlay:
        if self._overlay is None:
            self._overlay = HoverOverlay(self)
        return self._overlay

    def show_overlay(self) -> None:
        self.ensure_overlay().show_now()
        self.setZValue(HOVER_Z)

    def hoverEnterEvent(self, event: QGraphicsSceneHoverEvent) -> None:  # noqa: N802
        # Also delivered when the pointer re-enters through one of the buttons.
        self.show_overlay()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event: QGraphicsSceneHoverEvent) -> None:  # noqa: N802
        if self._overlay is not None:
            self._overlay.schedule_hide()
        super().hoverLeaveEvent(event)

    def on_overlay_hidden(self) -> None:
        self.setZValue(NODE_Z)

    def on_add_child_clicked(self) -> None:
        if self._host is not None:
            self._host.request_add_child(self.node_id)

    def on_edit_clicked(self) -> None:
        if self._host is not None:
            self._host.request_edit(self.node_id)

    # ----------------------------------------------------------- edit mode
    @property
    def is_editing(self) -> bool:
        return self._editing

    def begin_edit(self) -> None:
        """Make the label editable, focus it and select all of its text."""
        if self._editing:
            return
        self._editing = True
        self._edit_start_text = editor_text(self._text.document())
        self._text.setTextInteractionFlags(Qt.TextInteractionFlag.TextEditorInteraction)
        self._text.setFocus(Qt.FocusReason.OtherFocusReason)
        cursor = self._text.textCursor()
        cursor.select(QTextCursor.SelectionType.Document)
        self._text.setTextCursor(cursor)

    def edited_text(self) -> str:
        """The name to commit: the label verbatim if the text was not changed."""
        current = editor_text(self._text.document())
        return self.label if current == self._edit_start_text else current

    def end_edit(self) -> None:
        """Leave edit mode, restoring the displayed text to the current label.

        The caller decides whether :meth:`edited_text` is committed (the scene
        reads it before calling this).
        """
        if not self._editing:
            return
        self._editing = False
        cursor = self._text.textCursor()
        cursor.clearSelection()
        self._text.setTextCursor(cursor)
        self._text.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self._text.clearFocus()
        self._measure()

    def on_editor_commit(self) -> None:
        if self._host is not None:
            self._host.request_commit(self.node_id)

    def on_editor_cancel(self) -> None:
        if self._host is not None:
            self._host.request_cancel(self.node_id)

    # ------------------------------------------------------------ geometry
    def box_rect(self) -> QRectF:
        """The box in item coordinates (origin = top-left)."""
        return QRectF(0.0, 0.0, self._size[0], self._size[1])

    def boundingRect(self) -> QRectF:  # noqa: N802 - Qt override
        half = NODE_BOUNDING_MARGIN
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
        if self.isSelected():
            return QPen(theme.selection_border(), theme.SELECTION_BORDER_WIDTH)
        if self._is_root:
            return QPen(theme.root_border(), theme.ROOT_BORDER_WIDTH)
        return QPen(theme.node_border(), theme.NODE_BORDER_WIDTH)
