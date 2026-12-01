"""All fonts, colors and visual constants live here."""

from __future__ import annotations

from typing import Final

from PySide6.QtGui import QColor, QFont

WINDOW_TITLE: Final = "Gentree"
DEFAULT_WINDOW_WIDTH: Final = 1100
DEFAULT_WINDOW_HEIGHT: Final = 750

# --- node boxes
NODE_CORNER_RADIUS: Final = 8.0
NODE_BORDER_WIDTH: Final = 1.0
ROOT_BORDER_WIDTH: Final = 2.5
NODE_FONT_POINT_SIZE: Final = 11.0

# --- selection
SELECTION_BORDER_WIDTH: Final = 2.5

# --- hover overlay buttons (device pixels: they counter-scale with zoom)
BUTTON_HEIGHT: Final = 22.0
BUTTON_H_PADDING: Final = 8.0
BUTTON_CORNER_RADIUS: Final = 6.0
BUTTON_BORDER_WIDTH: Final = 1.0
BUTTON_GAP: Final = 4.0  # between the box's bottom edge and the + Child button
BUTTON_FONT_POINT_SIZE: Final = 9.0

# --- edges
EDGE_WIDTH: Final = 1.5

# --- view
VIEW_BACKGROUND_HEX: Final = "#f4f5f7"
NODE_FILL_HEX: Final = "#ffffff"
NODE_BORDER_HEX: Final = "#9aa3ad"
ROOT_BORDER_HEX: Final = "#2f6fdf"
NODE_TEXT_HEX: Final = "#1d2329"
EDGE_HEX: Final = "#8a939c"
SELECTION_BORDER_HEX: Final = "#f08a24"
BUTTON_FILL_HEX: Final = "#2f6fdf"
BUTTON_HOVER_FILL_HEX: Final = "#1f56b8"
BUTTON_BORDER_HEX: Final = "#1d4a9c"
BUTTON_TEXT_HEX: Final = "#ffffff"


def node_font() -> QFont:
    """Font used for names in boxes (also used to measure them)."""
    font = QFont()
    font.setPointSizeF(NODE_FONT_POINT_SIZE)
    return font


def view_background() -> QColor:
    return QColor(VIEW_BACKGROUND_HEX)


def node_fill() -> QColor:
    return QColor(NODE_FILL_HEX)


def node_border() -> QColor:
    return QColor(NODE_BORDER_HEX)


def root_border() -> QColor:
    return QColor(ROOT_BORDER_HEX)


def node_text() -> QColor:
    return QColor(NODE_TEXT_HEX)


def edge_color() -> QColor:
    return QColor(EDGE_HEX)


def selection_border() -> QColor:
    return QColor(SELECTION_BORDER_HEX)


def button_font() -> QFont:
    """Font for the hover overlay buttons (+ Child, Edit)."""
    font = QFont()
    font.setPointSizeF(BUTTON_FONT_POINT_SIZE)
    return font


def button_fill(hovered: bool = False) -> QColor:
    return QColor(BUTTON_HOVER_FILL_HEX if hovered else BUTTON_FILL_HEX)


def button_border() -> QColor:
    return QColor(BUTTON_BORDER_HEX)


def button_text() -> QColor:
    return QColor(BUTTON_TEXT_HEX)
