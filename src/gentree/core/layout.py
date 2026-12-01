"""Top-down tidy tree layout engine (pure, deterministic, O(n), non-recursive).

Coordinates
-----------
:func:`compute` returns, for every node id, the **top-left corner** ``(x, y)``
of the node's box in scene units (y grows downwards). The leftmost edge of the
whole tree is at ``x = 0`` and the root's top edge is at ``y = 0``.

Box sizes are measured by the UI (text measurement is not a core concern) and
passed in as ``sizes``; they are clamped with :func:`clamp_size` so the UI
must draw boxes using the same clamped sizes. :func:`box_size_for_content`
turns a measured text size into a box size (adds padding, clamps).

Algorithm
---------
Each subtree occupies its own horizontal band; sibling bands are separated by
``h_gap`` and never interleave, so boxes cannot overlap. A parent is centred
on the midpoint of its first and last child's centres. The engine tracks each
subtree's left/right extent around the node centre rather than one width. When a
parent wider than its children's centre span sits over children of unequal
widths, centring makes the parent box overhang one side of the children's band;
the band is widened on that side instead of shrinking a neighbour gap below
``h_gap``. Per parent, ``span - max(box_w, sum(children's actual spans) +
h_gap * (k - 1))`` is at most ``(max_box_w - 2 * min_box_w - h_gap) / 2`` (4
units with the defaults; an upper bound, not tight). Across the tree, the
excess over the literal recursive ``subtree_w`` formula accumulates once per
overhanging parent and is unbounded in total (e.g. a 320-wide root over leaves
140 and 150 spans 323.5 instead of 322; k such parents side by side add up).
No overlap, full ``h_gap``, centring and sibling order always hold.
Rows are top-aligned: every row is as tall as its tallest box, and the next
row starts ``v_gap`` below it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from gentree.core.model import TreeModel

__all__ = [
    "DEFAULT_CONFIG",
    "LayoutConfig",
    "Position",
    "Size",
    "box_size_for_content",
    "clamp_size",
    "compute",
]

Size = tuple[float, float]
Position = tuple[float, float]


@dataclass(frozen=True)
class LayoutConfig:
    """Layout constants (scene units)."""

    h_gap: float = 32.0
    v_gap: float = 72.0
    min_box_w: float = 140.0
    min_box_h: float = 56.0
    padding: float = 12.0
    max_box_w: float = 320.0

    def __post_init__(self) -> None:
        if self.h_gap < 0 or self.v_gap < 0 or self.padding < 0:
            raise ValueError("gaps and padding must be non-negative")
        if self.min_box_w <= 0 or self.min_box_h <= 0:
            raise ValueError("minimum box size must be positive")
        if self.max_box_w < self.min_box_w:
            raise ValueError("max_box_w must be >= min_box_w")


DEFAULT_CONFIG = LayoutConfig()


def clamp_size(size: Size | None, config: LayoutConfig = DEFAULT_CONFIG) -> Size:
    """Clamp a box size to ``[min_box_w, max_box_w] x [min_box_h, inf)``.

    ``None`` (unmeasured) yields the minimum box. Idempotent.
    """
    if size is None:
        return (config.min_box_w, config.min_box_h)
    w, h = size
    w = min(max(w, config.min_box_w), config.max_box_w)
    h = max(h, config.min_box_h)
    return (w, h)


def box_size_for_content(
    content_w: float, content_h: float, config: LayoutConfig = DEFAULT_CONFIG
) -> Size:
    """Box size for a measured text block: content plus padding on each side, clamped.

    The UI should wrap text at ``max_box_w - 2 * padding`` so it fits the box.
    """
    return clamp_size((content_w + 2 * config.padding, content_h + 2 * config.padding), config)


def compute(
    model: TreeModel,
    sizes: Mapping[str, Size],
    config: LayoutConfig = DEFAULT_CONFIG,
) -> dict[str, Position]:
    """Return the top-left ``(x, y)`` of every node's box.

    ``sizes`` maps node ids to box sizes (missing ids use the minimum box;
    extra ids are ignored). Every size is passed through :func:`clamp_size`.
    Pure: neither ``model`` nor ``sizes`` is modified.
    """
    order = list(model.iter_preorder())
    gap = config.h_gap
    width: dict[str, float] = {}
    height: dict[str, float] = {}
    for nid in order:
        width[nid], height[nid] = clamp_size(sizes.get(nid), config)

    # Post-order pass: subtree extents relative to the node's centre, and each
    # child's centre offset relative to its parent's centre.
    left: dict[str, float] = {}
    right: dict[str, float] = {}
    offset: dict[str, float] = {}
    for nid in reversed(order):
        half = width[nid] / 2
        children = model.node(nid).children
        if not children:
            left[nid], right[nid] = -half, half
            continue
        cursor = 0.0
        centres: list[float] = []
        for cid in children:
            centres.append(cursor - left[cid])
            cursor += right[cid] - left[cid] + gap
        mid = (centres[0] + centres[-1]) / 2
        for cid, centre in zip(children, centres, strict=True):
            offset[cid] = centre - mid
        first, last = children[0], children[-1]
        left[nid] = min(-half, offset[first] + left[first])
        right[nid] = max(half, offset[last] + right[last])

    # Row tops: each row is as tall as its tallest box.
    depth: dict[str, int] = {}
    row_h: list[float] = []
    for nid in order:
        parent = model.node(nid).parent_id
        d = 0 if parent is None else depth[parent] + 1
        depth[nid] = d
        if d == len(row_h):
            row_h.append(height[nid])
        elif height[nid] > row_h[d]:
            row_h[d] = height[nid]
    row_y: list[float] = []
    y = 0.0
    for h in row_h:
        row_y.append(y)
        y += h + config.v_gap

    # Pre-order pass: absolute centres, then top-left corners.
    centre_x: dict[str, float] = {}
    result: dict[str, Position] = {}
    for nid in order:
        parent = model.node(nid).parent_id
        cx = -left[nid] if parent is None else centre_x[parent] + offset[nid]
        centre_x[nid] = cx
        result[nid] = (cx - width[nid] / 2, row_y[depth[nid]])
    return result
