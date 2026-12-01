"""Tests for the tidy tree layout engine (M3)."""

from __future__ import annotations

import copy
from dataclasses import FrozenInstanceError

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from gentree.core.layout import (
    DEFAULT_CONFIG,
    LayoutConfig,
    Position,
    Size,
    box_size_for_content,
    clamp_size,
    compute,
)
from gentree.core.model import Node, TreeModel, new_node_id

EPS = 1e-6


# ----------------------------------------------------------------- helpers
def tree_from_parents(parents: list[int]) -> tuple[TreeModel, list[str]]:
    """Node 0 is the root; node i+1 gets parent ``parents[i] % (i+1)``."""
    ids = [new_node_id() for _ in range(len(parents) + 1)]
    nodes = [Node(id=ids[0])]
    for i, p in enumerate(parents):
        nodes.append(Node(id=ids[i + 1], parent_id=ids[p % (i + 1)]))
    by_id = {n.id: n for n in nodes}
    for n in nodes[1:]:
        assert n.parent_id is not None
        by_id[n.parent_id].children.append(n.id)
    return TreeModel.from_nodes(nodes), ids


def chain(n: int) -> tuple[TreeModel, list[str]]:
    return tree_from_parents(list(range(n)))


Rect = tuple[float, float, float, float]


def rects(
    model: TreeModel, pos: dict[str, Position], sizes: dict[str, Size], cfg: LayoutConfig
) -> dict[str, Rect]:
    out: dict[str, Rect] = {}
    for nid in model.iter_preorder():
        w, h = clamp_size(sizes.get(nid), cfg)
        x, y = pos[nid]
        out[nid] = (x, y, w, h)
    return out


def centre_x(r: Rect) -> float:
    return r[0] + r[2] / 2


def overlaps(a: Rect, b: Rect) -> bool:
    return (
        a[0] < b[0] + b[2] - EPS
        and b[0] < a[0] + a[2] - EPS
        and a[1] < b[1] + b[3] - EPS
        and b[1] < a[1] + a[3] - EPS
    )


def assert_layout_properties(
    model: TreeModel, sizes: dict[str, Size], cfg: LayoutConfig = DEFAULT_CONFIG
) -> dict[str, Rect]:
    pos = compute(model, sizes, cfg)
    assert set(pos) == set(model.iter_preorder())
    r = rects(model, pos, sizes, cfg)
    boxes = list(r.values())
    # no overlap (all pairs)
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            assert not overlaps(boxes[i], boxes[j])
    # leftmost edge at 0, root at top
    assert min(b[0] for b in boxes) == pytest.approx(0.0, abs=EPS)
    assert r[model.root_id][1] == 0.0
    for node in model.nodes():
        if node.children:
            # centring
            first, last = r[node.children[0]], r[node.children[-1]]
            assert centre_x(r[node.id]) == pytest.approx(
                (centre_x(first) + centre_x(last)) / 2, abs=EPS
            )
            # sibling order with at least h_gap between boxes
            for a, b in zip(node.children, node.children[1:], strict=False):
                assert r[a][0] + r[a][2] + cfg.h_gap <= r[b][0] + EPS
    # rows: same y per depth; next row starts v_gap below the tallest box
    row_y: dict[int, float] = {}
    row_h: dict[int, float] = {}
    for nid in model.iter_preorder():
        d = model.depth(nid)
        row_y.setdefault(d, r[nid][1])
        assert r[nid][1] == pytest.approx(row_y[d])
        row_h[d] = max(row_h.get(d, 0.0), r[nid][3])
    for d in range(1, len(row_y)):
        assert row_y[d] == pytest.approx(row_y[d - 1] + row_h[d - 1] + cfg.v_gap)
    return r


size_st = st.tuples(
    st.floats(min_value=0, max_value=600, allow_nan=False),
    st.floats(min_value=0, max_value=300, allow_nan=False),
)


# --------------------------------------------------------------- config/sizes
def test_default_config_values() -> None:
    c = LayoutConfig()
    assert (c.h_gap, c.v_gap, c.min_box_w, c.min_box_h, c.padding, c.max_box_w) == (
        32,
        72,
        140,
        56,
        12,
        320,
    )


def test_config_is_frozen_and_validated() -> None:
    with pytest.raises(FrozenInstanceError):
        DEFAULT_CONFIG.h_gap = 1  # type: ignore[misc]
    with pytest.raises(ValueError):
        LayoutConfig(h_gap=-1)
    with pytest.raises(ValueError):
        LayoutConfig(min_box_w=0)
    with pytest.raises(ValueError):
        LayoutConfig(max_box_w=100, min_box_w=140)


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        (None, (140, 56)),
        ((0, 0), (140, 56)),
        ((10, 10), (140, 56)),
        ((200, 80), (200, 80)),
        ((320, 56), (320, 56)),
        ((1000, 500), (320, 500)),
    ],
)
def test_clamp_size(size: Size | None, expected: Size) -> None:
    assert clamp_size(size) == expected
    assert clamp_size(clamp_size(size)) == expected


def test_box_size_for_content_adds_padding() -> None:
    assert box_size_for_content(150, 40) == (174, 64)
    assert box_size_for_content(0, 0) == (140, 56)
    assert box_size_for_content(900, 20) == (320, 56)


# -------------------------------------------------------------- basic shapes
def test_single_root_at_origin() -> None:
    model = TreeModel()
    assert compute(model, {}) == {model.root_id: (0.0, 0.0)}


def test_root_with_two_children_exact() -> None:
    model, ids = tree_from_parents([0, 0])
    pos = compute(model, {})
    # children band: 140 + 32 + 140 = 312; root centred at 156
    assert pos[ids[1]] == (0.0, 128.0)
    assert pos[ids[2]] == (172.0, 128.0)
    assert pos[ids[0]] == (156 - 70, 0.0)


def test_coordinates_are_top_left() -> None:
    model, ids = tree_from_parents([0])
    sizes = {ids[0]: (300.0, 100.0), ids[1]: (140.0, 56.0)}
    pos = compute(model, sizes)
    # wide root: centre 150; child centred below it; next row after tallest (100) + 72
    assert pos[ids[0]] == (0.0, 0.0)
    assert pos[ids[1]] == (150 - 70, 172.0)


def test_subtree_width_formula_with_uniform_boxes() -> None:
    model, _ids = tree_from_parents([0, 0, 0, 1, 1, 2, 5, 5, 5])
    cfg = DEFAULT_CONFIG
    r = assert_layout_properties(model, {})
    sw: dict[str, float] = {}
    for nid in reversed(list(model.iter_preorder())):
        kids = model.node(nid).children
        band = sum(sw[c] for c in kids) + cfg.h_gap * (len(kids) - 1) if kids else 0.0
        sw[nid] = max(cfg.min_box_w, band)
    total = max(b[0] + b[2] for b in r.values()) - min(b[0] for b in r.values())
    assert total == pytest.approx(sw[model.root_id])


def test_wide_parent_over_asymmetric_children_keeps_guarantees() -> None:
    # root -> [s, a]; a (very wide) -> b -> [c, d -> [e, f]]. b's subtree is
    # asymmetric, so a's box (centred over b) sticks out to the left of b's band
    # and must push the band right instead of overlapping s.
    model, ids = tree_from_parents([0, 0, 2, 3, 3, 5, 5])
    cfg = LayoutConfig(max_box_w=1000)
    sizes = {ids[2]: (1000.0, 56.0)}
    r = assert_layout_properties(model, sizes, cfg)
    s, a, b = r[ids[1]], r[ids[2]], r[ids[3]]
    assert centre_x(a) == pytest.approx(centre_x(b))
    assert s[0] + s[2] + cfg.h_gap == pytest.approx(a[0])
    # the band is wider than the subtree_w formula (max(w, children band)) would say
    band_left = min(r[i][0] for i in ids[3:])
    assert band_left > a[0]


def test_unequal_children_under_wide_parent_exceed_formula_within_bound() -> None:
    """Regression (M3 review): documented divergence from the literal subtree_w formula.

    Root 320 over leaves 140 and 150: the formula says max(320, 140 + 150 + 32) = 322,
    but centring the root on the child-centre midpoint (158.5) makes it overhang the
    children's band by 1.5 on the left, so the span is 323.5. The gap stays >= h_gap.
    """
    cfg = DEFAULT_CONFIG
    model, ids = tree_from_parents([0, 0])
    sizes = {ids[0]: (320.0, 56.0), ids[1]: (140.0, 56.0), ids[2]: (150.0, 56.0)}
    r = assert_layout_properties(model, sizes)
    root, a, b = r[ids[0]], r[ids[1]], r[ids[2]]
    span = max(x + w for x, _, w, _ in r.values()) - min(x for x, _, _, _ in r.values())
    assert span == pytest.approx(323.5)
    formula = max(320.0, 140.0 + 150.0 + cfg.h_gap)
    assert 0 < span - formula <= (cfg.max_box_w - 2 * cfg.min_box_w - cfg.h_gap) / 2
    assert root[0] == pytest.approx(0.0)
    assert a[0] == pytest.approx(1.5)
    assert b[0] - (a[0] + a[2]) >= cfg.h_gap - EPS
    assert centre_x(root) == pytest.approx((centre_x(a) + centre_x(b)) / 2)
    assert centre_x(root) - a[0] == pytest.approx(158.5)


@settings(max_examples=200, deadline=None)
@given(
    parents=st.lists(st.integers(min_value=0, max_value=10_000), max_size=30),
    raw_sizes=st.lists(size_st, max_size=31),
)
def test_property_excess_over_formula_is_bounded(parents: list[int], raw_sizes: list[Size]) -> None:
    """Each subtree's span exceeds the formula's max(w, band) by at most the documented bound."""
    cfg = DEFAULT_CONFIG
    model, ids = tree_from_parents(parents)
    sizes = dict(zip(ids, raw_sizes, strict=False))
    r = assert_layout_properties(model, sizes)
    bound = (cfg.max_box_w - 2 * cfg.min_box_w - cfg.h_gap) / 2
    span: dict[str, tuple[float, float]] = {}
    for nid in reversed(list(model.iter_preorder())):
        x, _, w, _ = r[nid]
        lo, hi = x, x + w
        kids = model.node(nid).children
        for c in kids:
            lo, hi = min(lo, span[c][0]), max(hi, span[c][1])
        span[nid] = (lo, hi)
        if kids:
            band = sum(span[c][1] - span[c][0] for c in kids) + cfg.h_gap * (len(kids) - 1)
            assert (hi - lo) - max(w, band) <= bound + EPS


def test_tallest_box_defines_row_height() -> None:
    model, ids = tree_from_parents([0, 0, 1])
    sizes = {ids[2]: (140.0, 200.0)}
    pos = compute(model, sizes)
    assert pos[ids[1]][1] == pos[ids[2]][1] == 56 + 72
    assert pos[ids[3]][1] == 128 + 200 + 72


def test_missing_and_extra_sizes() -> None:
    model, ids = tree_from_parents([0])
    sizes = {"not-a-node": (999.0, 999.0)}
    assert compute(model, sizes) == compute(model, {})
    assert set(compute(model, sizes)) == set(ids)


def test_sizes_are_clamped() -> None:
    model, ids = tree_from_parents([0, 0])
    tiny = {i: (1.0, 1.0) for i in ids}
    assert compute(model, tiny) == compute(model, {})
    huge = {i: (5000.0, 56.0) for i in ids}
    capped = {i: (320.0, 56.0) for i in ids}
    assert compute(model, huge) == compute(model, capped)
    pos = compute(model, huge)
    assert pos[ids[2]][0] - pos[ids[1]][0] == 320 + 32


def test_custom_config() -> None:
    model, ids = tree_from_parents([0, 0])
    cfg = LayoutConfig(h_gap=10, v_gap=20, min_box_w=50, min_box_h=30, max_box_w=60)
    pos = compute(model, {}, cfg)
    assert pos[ids[1]] == (0.0, 50.0)
    assert pos[ids[2]] == (60.0, 50.0)
    assert_layout_properties(model, {i: (500.0, 10.0) for i in ids}, cfg)


def test_compute_is_pure() -> None:
    model, ids = tree_from_parents([0, 0, 1, 1, 2])
    sizes = {i: (150.0 + k, 60.0) for k, i in enumerate(ids)}
    before_sizes = dict(sizes)
    before_model = [copy.copy(n) for n in model.nodes()]
    events: list[object] = []
    model.changed.connect(events.append)
    compute(model, sizes)
    assert sizes == before_sizes
    assert list(model.nodes()) == before_model
    assert all(n.x == 0.0 and n.y == 0.0 for n in model.nodes())
    assert events == []


# ------------------------------------------------------------- large shapes
def test_wide_tree_100_children() -> None:
    model, ids = tree_from_parents([0] * 100)
    r = assert_layout_properties(model, {})
    kids = model.root.children
    assert [r[k][0] for k in kids] == sorted(r[k][0] for k in kids)
    assert r[kids[-1]][0] == pytest.approx(99 * (140 + 32))
    assert centre_x(r[ids[0]]) == pytest.approx((99 * 172 + 140) / 2)


def test_deep_chain_3000_no_recursion() -> None:
    model, ids = chain(3000)
    pos = compute(model, {})
    assert len(pos) == 3001
    xs = {p[0] for p in pos.values()}
    assert xs == {0.0}
    assert pos[ids[-1]][1] == pytest.approx(3000 * (56 + 72))


def test_large_tree_10000_nodes() -> None:
    import random

    rng = random.Random(42)
    parents = [rng.randrange(i + 1) for i in range(10_000)]
    model, _ = tree_from_parents(parents)
    pos = compute(model, {})
    assert len(pos) == 10_001


# -------------------------------------------------------- property tests
@settings(max_examples=150, deadline=None)
@given(
    parents=st.lists(st.integers(min_value=0, max_value=10_000), max_size=40),
    raw_sizes=st.lists(size_st, max_size=41),
)
def test_property_layout_guarantees(parents: list[int], raw_sizes: list[Size]) -> None:
    model, ids = tree_from_parents(parents)
    sizes = dict(zip(ids, raw_sizes, strict=False))
    assert_layout_properties(model, sizes)


@settings(max_examples=60, deadline=None)
@given(
    parents=st.lists(st.integers(min_value=0, max_value=10_000), max_size=40),
    raw_sizes=st.lists(size_st, max_size=41),
    h_gap=st.floats(min_value=0, max_value=100),
    v_gap=st.floats(min_value=0, max_value=100),
)
def test_property_guarantees_with_custom_gaps(
    parents: list[int], raw_sizes: list[Size], h_gap: float, v_gap: float
) -> None:
    model, ids = tree_from_parents(parents)
    cfg = LayoutConfig(h_gap=h_gap, v_gap=v_gap)
    assert_layout_properties(model, dict(zip(ids, raw_sizes, strict=False)), cfg)


@settings(max_examples=100, deadline=None)
@given(
    parents=st.lists(st.integers(min_value=0, max_value=10_000), max_size=40),
    raw_sizes=st.lists(size_st, max_size=41),
)
def test_property_deterministic(parents: list[int], raw_sizes: list[Size]) -> None:
    model, ids = tree_from_parents(parents)
    sizes = dict(zip(ids, raw_sizes, strict=False))
    first = compute(model, sizes)
    assert compute(model, sizes) == first
    reordered = dict(reversed(list(sizes.items())))
    assert compute(model, reordered) == first
    clone = TreeModel.from_nodes(model.nodes())
    assert compute(clone, sizes) == first


@settings(max_examples=100, deadline=None)
@given(parents=st.lists(st.integers(min_value=0, max_value=10_000), min_size=1, max_size=40))
def test_property_sibling_order_follows_children_list(parents: list[int]) -> None:
    model, _ = tree_from_parents(parents)
    pos = compute(model, {})
    for node in model.nodes():
        xs = [pos[c][0] for c in node.children]
        assert xs == sorted(xs)
        assert len(set(xs)) == len(xs)


@settings(max_examples=60, deadline=None)
@given(parents=st.lists(st.integers(min_value=0, max_value=10_000), max_size=30))
def test_property_adding_leaf_keeps_guarantees(parents: list[int]) -> None:
    from gentree.core.commands import AddChildCommand, UndoStack

    model, ids = tree_from_parents(parents)
    UndoStack(model).push(AddChildCommand(ids[len(ids) // 2], "new", index=0))
    assert_layout_properties(model, {})
