"""Independent M3 verification tests (tester). Layout engine."""

from __future__ import annotations

import ast
import copy
import itertools
import random
import time
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from gentree.core.commands import AddChildCommand, UndoStack
from gentree.core.layout import DEFAULT_CONFIG, LayoutConfig, clamp_size, compute
from gentree.core.model import Node, TreeModel

EPS = 1e-6
LAYOUT_PY = Path(__file__).resolve().parents[2] / "src" / "gentree" / "core" / "layout.py"

Sizes = dict[str, tuple[float, float]]


def build(parents: list[int]) -> tuple[TreeModel, list[str]]:
    """ids are "n0".."nk"; node i+1 hangs under parents[i] % (i+1)."""
    ids = [f"n{i}" for i in range(len(parents) + 1)]
    nodes = {ids[0]: Node(id=ids[0])}
    for i, p in enumerate(parents):
        nid, pid = ids[i + 1], ids[p % (i + 1)]
        nodes[nid] = Node(id=nid, parent_id=pid)
        nodes[pid].children.append(nid)
    return TreeModel.from_nodes(nodes.values()), ids


def depth_map(model: TreeModel) -> dict[str, int]:
    return {nid: model.depth(nid) for nid in model}


def boxes(
    model: TreeModel, sizes: Sizes, cfg: LayoutConfig = DEFAULT_CONFIG
) -> dict[str, tuple[float, float, float, float]]:
    pos = compute(model, sizes, cfg)
    assert set(pos) == set(model)
    out = {}
    for nid, (x, y) in pos.items():
        w, h = clamp_size(sizes.get(nid), cfg)
        out[nid] = (x, y, w, h)
    return out


def check_guarantees(model: TreeModel, sizes: Sizes, cfg: LayoutConfig = DEFAULT_CONFIG) -> None:
    b = boxes(model, sizes, cfg)
    depths = depth_map(model)
    # Rows: same y per level; next row = previous + tallest + v_gap.
    rows: dict[int, list[str]] = {}
    for nid, d in depths.items():
        rows.setdefault(d, []).append(nid)
    y_expected = 0.0
    for d in range(len(rows)):
        ys = {b[n][1] for n in rows[d]}
        assert len(ys) == 1, f"row {d} not aligned: {ys}"
        assert abs(ys.pop() - y_expected) < EPS
        y_expected += max(b[n][3] for n in rows[d]) + cfg.v_gap
    # No overlap anywhere and at least h_gap between neighbours on the same row
    # (covers boxes from different subtrees).
    for d, members in rows.items():
        ordered = sorted(members, key=lambda n: b[n][0])
        for a, c in itertools.pairwise(ordered):
            assert b[a][0] + b[a][2] + cfg.h_gap <= b[c][0] + EPS, f"row {d}: {a} vs {c}"
    # Brute-force pairwise rectangle overlap for small trees.
    if len(b) <= 80:
        items = list(b.items())
        for i, (_, r1) in enumerate(items):
            for _, r2 in items[i + 1 :]:
                overlap_x = r1[0] < r2[0] + r2[2] - EPS and r2[0] < r1[0] + r1[2] - EPS
                overlap_y = r1[1] < r2[1] + r2[3] - EPS and r2[1] < r1[1] + r1[3] - EPS
                assert not (overlap_x and overlap_y)
    # Sibling order and parent centring.
    for nid in model:
        kids = model.children_of(nid)
        xs = [b[k][0] for k in kids]
        assert xs == sorted(xs) and len(set(xs)) == len(xs)
        if kids:
            first, last = b[kids[0]], b[kids[-1]]
            mid = (first[0] + first[2] / 2 + last[0] + last[2] / 2) / 2
            assert abs(b[nid][0] + b[nid][2] / 2 - mid) < EPS
    # Documented normalisation: leftmost edge at 0, root top at 0.
    assert abs(min(r[0] for r in b.values())) < EPS
    assert b[model.root_id][1] == 0.0


def spec_reference(model: TreeModel, sizes: Sizes, cfg: LayoutConfig) -> dict[str, float]:
    """Literal CLAUDE.md formula: returns box left x for each node (iterative)."""
    order = list(model.iter_preorder())
    w = {n: clamp_size(sizes.get(n), cfg)[0] for n in order}
    sw: dict[str, float] = {}
    for n in reversed(order):
        kids = model.children_of(n)
        if kids:
            total = sum(sw[k] for k in kids) + cfg.h_gap * (len(kids) - 1)
            sw[n] = max(w[n], total)
        else:
            sw[n] = w[n]
    band_left = {model.root_id: 0.0}
    centre: dict[str, float] = {}
    # children placement top-down
    for n in order:
        kids = model.children_of(n)
        if not kids:
            continue
        total = sum(sw[k] for k in kids) + cfg.h_gap * (len(kids) - 1)
        cur = band_left[n] + (sw[n] - total) / 2
        for k in kids:
            band_left[k] = cur
            cur += sw[k] + cfg.h_gap
    for n in reversed(order):
        kids = model.children_of(n)
        if kids:
            centre[n] = (centre[kids[0]] + centre[kids[-1]]) / 2
        else:
            centre[n] = band_left[n] + w[n] / 2
    return {n: centre[n] - w[n] / 2 for n in order}


parents_st = st.lists(st.integers(min_value=0, max_value=10**6), min_size=0, max_size=50)


# --------------------------------------------------------------- defaults
def test_defaults_match_spec() -> None:
    c = DEFAULT_CONFIG
    assert (c.h_gap, c.v_gap, c.min_box_w, c.min_box_h, c.padding, c.max_box_w) == (
        32,
        72,
        140,
        56,
        12,
        320,
    )
    assert LayoutConfig() == DEFAULT_CONFIG


# ------------------------------------------------------------- guarantees
def test_single_root() -> None:
    m = TreeModel()
    assert compute(m, {}) == {m.root_id: (0.0, 0.0)}


@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow])
@given(
    parents_st,
    st.lists(
        st.tuples(st.floats(0, 600, allow_nan=False), st.floats(0, 300, allow_nan=False)),
        min_size=0,
        max_size=51,
    ),
)
def test_property_all_guarantees_random_sizes(
    parents: list[int], raw: list[tuple[float, float]]
) -> None:
    model, ids = build(parents)
    sizes = dict(zip(ids, raw, strict=False))
    check_guarantees(model, sizes)


@settings(max_examples=100, suppress_health_check=[HealthCheck.too_slow])
@given(
    parents_st,
    st.floats(0, 100),
    st.floats(0, 200),
    st.floats(1, 300),
    st.floats(1, 100),
)
def test_property_guarantees_custom_config(
    parents: list[int], h_gap: float, v_gap: float, minw: float, minh: float
) -> None:
    cfg = LayoutConfig(h_gap=h_gap, v_gap=v_gap, min_box_w=minw, min_box_h=minh, max_box_w=minw * 3)
    model, ids = build(parents)
    rnd = random.Random(len(parents))
    sizes = {i: (rnd.uniform(0, minw * 4), rnd.uniform(0, 150)) for i in ids}
    check_guarantees(model, sizes, cfg)


def test_cross_subtree_cousins_do_not_overlap() -> None:
    # Two subtrees whose deep rows would collide if subtrees were only spaced by
    # their top boxes.
    m = TreeModel()
    s = UndoStack(m)
    a = AddChildCommand(m.root_id, "a")
    b = AddChildCommand(m.root_id, "b")
    s.push(a)
    s.push(b)
    for parent in (a.node_id, b.node_id):
        cur = parent
        for _ in range(4):
            kids = [AddChildCommand(cur, str(i)) for i in range(3)]
            for k in kids:
                s.push(k)
            cur = kids[0].node_id if parent == b.node_id else kids[-1].node_id
    sizes = {nid: (320.0, 200.0) for nid in m}
    check_guarantees(m, sizes)


def test_wide_100_and_deep_chain_20000() -> None:
    model, _ = build([0] * 100)
    check_guarantees(model, {})
    chain, ids = build(list(range(20000)))
    pos = compute(chain, {})
    # all chain boxes are min-size so share one x; y grows by 56+72 each level
    assert {x for x, _ in pos.values()} == {0.0}
    assert pos[ids[-1]][1] == 20000 * (56 + 72)


def test_tallest_box_per_level_affects_only_next_rows() -> None:
    model, ids = build([0, 0, 1, 2])  # n1,n2 under root; n3 under n1; n4 under n2
    sizes = {ids[2]: (140.0, 300.0)}
    pos = compute(model, sizes)
    assert pos[ids[1]][1] == pos[ids[2]][1] == 56 + 72
    assert pos[ids[3]][1] == pos[ids[4]][1] == 56 + 72 + 300 + 72


# -------------------------------------------------------------- spec formula
@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow])
@given(parents_st)
def test_equals_spec_formula_uniform_sizes(parents: list[int]) -> None:
    model, _ = build(parents)
    for size in [(140.0, 56.0), (320.0, 56.0), (217.0, 90.0)]:
        sizes = {n: size for n in model}
        ref = spec_reference(model, sizes, DEFAULT_CONFIG)
        got = compute(model, sizes)
        for n in model:
            assert abs(got[n][0] - ref[n]) < EPS


@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow])
@given(parents_st, st.lists(st.floats(140, 200), min_size=51, max_size=51))
def test_equals_spec_formula_when_parents_fit(parents: list[int], widths: list[float]) -> None:
    # Widths in [140, 200]: any parent with >=2 children is narrower than the
    # children's span (>= 140 + 32 + 140 centre distance), so no parent sticks out.
    model, ids = build(parents)
    sizes = {i: (w, 56.0) for i, w in zip(ids, widths, strict=False)}
    ref = spec_reference(model, sizes, DEFAULT_CONFIG)
    got = compute(model, sizes)
    for n in model:
        assert abs(got[n][0] - ref[n]) < EPS


def _span(model: TreeModel, sizes: Sizes, cfg: LayoutConfig = DEFAULT_CONFIG) -> float:
    b = boxes(model, sizes, cfg)
    return max(r[0] + r[2] for r in b.values()) - min(r[0] for r in b.values())


def _formula_root_width(model: TreeModel, sizes: Sizes, cfg: LayoutConfig) -> float:
    sw: dict[str, float] = {}
    for n in reversed(list(model.iter_preorder())):
        w = clamp_size(sizes.get(n), cfg)[0]
        kids = model.children_of(n)
        band = sum(sw[k] for k in kids) + cfg.h_gap * (len(kids) - 1) if kids else 0.0
        sw[n] = max(w, band)
    return sw[model.root_id]


def _bound(cfg: LayoutConfig) -> float:
    return max(0.0, (cfg.max_box_w - 2 * cfg.min_box_w - cfg.h_gap) / 2)


def test_documented_divergence_example_exact() -> None:
    """Documented (decisions.md M3, layout.py): 320 over 140/150 spans 323.5, not 322."""
    model, ids = build([0, 0])
    sizes = {ids[0]: (320.0, 56.0), ids[1]: (140.0, 56.0), ids[2]: (150.0, 56.0)}
    b = boxes(model, sizes)
    assert _span(model, sizes) == pytest.approx(323.5)
    assert _formula_root_width(model, sizes, DEFAULT_CONFIG) == 322.0
    root, a, c = b[ids[0]], b[ids[1]], b[ids[2]]
    assert a[0] - root[0] == pytest.approx(1.5)  # overhang on the left
    assert root[0] + root[2] / 2 == pytest.approx((a[0] + a[2] / 2 + c[0] + c[2] / 2) / 2)
    assert c[0] - (a[0] + a[2]) >= 32 - EPS
    assert _bound(DEFAULT_CONFIG) == 4.0


def test_bound_holds_on_two_leaf_sweep() -> None:
    # 320 parent over leaves 140 and 140+d, d in [0, 180]. Documented bound is an
    # upper bound (4); the observed maximum is 2.0 (at d = 8), so it is not tight.
    model, ids = build([0, 0])
    worst = 0.0
    for step in range(0, 1801):
        d = step / 10
        sizes = {ids[0]: (320.0, 56.0), ids[1]: (140.0, 56.0), ids[2]: (140.0 + d, 56.0)}
        excess = _span(model, sizes) - _formula_root_width(model, sizes, DEFAULT_CONFIG)
        assert -EPS <= excess <= _bound(DEFAULT_CONFIG) + EPS
        worst = max(worst, excess)
    assert worst == pytest.approx(2.0)


def _per_subtree_excess(model: TreeModel, sizes: Sizes, cfg: LayoutConfig) -> float:
    """Max over parents of span - max(w, sum(actual child spans) + gaps)."""
    b = boxes(model, sizes, cfg)
    span: dict[str, tuple[float, float]] = {}
    worst = 0.0
    for nid in reversed(list(model.iter_preorder())):
        x, _, w, _ = b[nid]
        lo, hi = x, x + w
        kids = model.children_of(nid)
        for k in kids:
            lo, hi = min(lo, span[k][0]), max(hi, span[k][1])
        span[nid] = (lo, hi)
        if kids:
            band = sum(span[k][1] - span[k][0] for k in kids) + cfg.h_gap * (len(kids) - 1)
            worst = max(worst, (hi - lo) - max(w, band))
    return worst


@settings(max_examples=300, suppress_health_check=[HealthCheck.too_slow])
@given(
    parents_st,
    st.lists(st.floats(0, 500, allow_nan=False), min_size=51, max_size=51),
    st.floats(0, 80),
    st.floats(20, 200),
    st.floats(1, 4),
)
def test_property_per_parent_excess_within_bound_any_config(
    parents: list[int], widths: list[float], h_gap: float, minw: float, ratio: float
) -> None:
    cfg = LayoutConfig(h_gap=h_gap, min_box_w=minw, max_box_w=minw * ratio)
    model, ids = build(parents)
    sizes = {i: (w, 56.0) for i, w in zip(ids, widths, strict=False)}
    assert _per_subtree_excess(model, sizes, cfg) <= _bound(cfg) + 1e-6


def test_bound_search_adversarial_shapes() -> None:
    """Exhaustive small search for the worst per-parent excess with defaults."""
    worst = 0.0
    widths = [140.0, 141.0, 150.0, 200.0, 320.0]
    shapes = [[0, 0], [0, 0, 0], [0, 0, 1, 1], [0, 0, 2, 2], [0, 1, 1], [0, 0, 1, 1, 2, 2]]
    for parents in shapes:
        model, ids = build(parents)
        n = len(ids)
        rnd = random.Random(n)
        for _ in range(400):
            sizes = {i: (rnd.choice(widths), 56.0) for i in ids}
            worst = max(worst, _per_subtree_excess(model, sizes, DEFAULT_CONFIG))
    assert worst <= 4.0 + EPS


def test_formula_excess_accumulates_across_subtrees() -> None:
    """Characterises current behaviour: the 4-unit bound is per parent, not per tree.

    k sibling subtrees, each a 320 parent over leaves 140 and 148, each overhang 2,
    so the whole tree exceeds the literal subtree_w formula by 2*k.
    """
    for k in (1, 2, 10):
        parents = [0] * k
        for c in range(1, k + 1):
            parents += [c, c]
        model, ids = build(parents)
        sizes: Sizes = {f"n{c}": (320.0, 56.0) for c in range(1, k + 1)}
        leaves = [i for i in ids if i not in sizes and i != "n0"]
        for j, leaf in enumerate(leaves):
            sizes[leaf] = (140.0 if j % 2 == 0 else 148.0, 56.0)
        excess = _span(model, sizes) - _formula_root_width(model, sizes, DEFAULT_CONFIG)
        assert excess == pytest.approx(2.0 * k)
        assert _per_subtree_excess(model, sizes, DEFAULT_CONFIG) <= 4.0 + EPS


# ----------------------------------------- M3 fixes: linear model/schema paths
def _old_check_missing_from_parent(model: TreeModel) -> bool:
    """Pre-fix O(k^2) rule: every non-root node is in its parent's children list."""
    nodes = model._nodes
    for n in nodes.values():
        if n.parent_id is not None:
            parent = nodes.get(n.parent_id)
            if parent is None or n.id not in parent.children:
                return False
    return True


def _corruptions(rnd: random.Random, model: TreeModel) -> None:
    nodes = model._nodes  # deliberate corruption for testing
    ids = list(nodes)
    victim = nodes[rnd.choice(ids)]
    kind = rnd.randrange(7)
    if kind == 0 and victim.children:
        victim.children.pop(rnd.randrange(len(victim.children)))
    elif kind == 1:
        other = nodes[rnd.choice(ids)]
        if victim.id != other.id:
            other.children.append(victim.id)
    elif kind == 2 and victim.parent_id is not None:
        victim.parent_id = rnd.choice(ids)
    elif kind == 3 and victim.children:
        victim.children.append(victim.children[0])
    elif kind == 4:
        victim.children.append("ghost")
    elif kind == 5 and victim.parent_id is not None:
        victim.parent_id = None
    elif kind == 6 and victim.children:
        # move a child id into a sibling's list without updating parent_id
        cid = victim.children.pop()
        nodes[rnd.choice(ids)].children.append(cid)


def test_set_based_invariant_check_catches_everything_old_rule_did() -> None:
    rnd = random.Random(1234)
    caught_missing = 0
    for trial in range(3000):
        model, _ = build([rnd.randrange(10**6) for _ in range(rnd.randrange(1, 25))])
        for _ in range(rnd.randrange(1, 3)):
            _corruptions(rnd, model)
        old_ok = _old_check_missing_from_parent(model)
        try:
            model.check_invariants()
            new_ok = True
        except Exception:
            new_ok = False
        if not old_ok:
            caught_missing += 1
            assert not new_ok, f"trial {trial}: new check missed an inconsistency"
    assert caught_missing > 100


def test_missing_from_parent_list_detected_even_if_listed_elsewhere() -> None:
    model, _ = build([0, 0, 1])
    nodes = model._nodes
    # n3's parent is n1, but n1 forgets it and n2 lists it instead.
    nodes["n1"].children.remove("n3")
    nodes["n2"].children.append("n3")
    with pytest.raises(Exception, match="n3"):
        model.check_invariants()


@settings(max_examples=150, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(st.tuples(st.integers(0, 10**6), st.integers(0, 10**6)), max_size=60))
def test_dump_order_equals_index_in_parent(ops: list[tuple[int, int]]) -> None:
    from gentree.core.schema import TreeDocument, dump_document, load_document

    model = TreeModel()
    stack = UndoStack(model)
    ids = [model.root_id]
    for p, idx in ops:
        parent = ids[p % len(ids)]
        k = len(model.children_of(parent))
        cmd = AddChildCommand(parent, "", index=idx % (k + 1))
        stack.push(cmd)
        ids.append(cmd.node_id)
    raw = dump_document(TreeDocument(model=model))
    assert [e["id"] for e in raw["nodes"]] == list(model.iter_preorder())
    for e in raw["nodes"]:
        expected = model.index_in_parent(e["id"])
        assert e["order"] == (0 if expected is None else expected)
    back = load_document(raw)
    assert [(n.id, n.children) for n in back.model.nodes()] == [
        (n.id, n.children) for n in model.nodes()
    ]


def test_dump_and_from_nodes_linear_on_wide_star() -> None:
    from gentree.core.schema import TreeDocument, dump_document

    def run(k: int) -> tuple[float, float]:
        t0 = time.perf_counter()
        model, _ = build([0] * k)
        t1 = time.perf_counter()
        dump_document(TreeDocument(model=model))
        t2 = time.perf_counter()
        return t1 - t0, t2 - t1

    small = min(run(2_000) for _ in range(3))
    large = min(run(40_000) for _ in range(3))
    for s, big in zip(small, large, strict=True):
        assert big / 40_000 < (s / 2_000) * 5, (small, large)


# ------------------------------------------------------ purity/determinism
def test_pure_no_mutation_no_events() -> None:
    model, ids = build([0, 0, 1, 1, 2])
    sizes: Sizes = {ids[1]: (999.0, 10.0), "unknown": (1.0, 1.0)}
    before_sizes = copy.deepcopy(sizes)
    before = [(n.id, n.parent_id, list(n.children), n.x, n.y, n.w, n.h) for n in model.nodes()]
    events: list[object] = []
    model.changed.connect(events.append)
    first = compute(model, sizes)
    second = compute(model, sizes)
    assert first == second
    assert first is not second
    assert sizes == before_sizes
    after = [(n.id, n.parent_id, list(n.children), n.x, n.y, n.w, n.h) for n in model.nodes()]
    assert after == before
    assert events == []
    first[ids[0]] = (5.0, 5.0)
    assert compute(model, sizes)[ids[0]] != (5.0, 5.0)


def test_deterministic_across_equivalent_models_and_size_orders() -> None:
    model, ids = build([random.Random(7).randrange(10**6) for _ in range(300)])
    rnd = random.Random(3)
    sizes = {i: (rnd.uniform(100, 400), rnd.uniform(40, 120)) for i in ids}
    shuffled_nodes = [
        Node(id=n.id, name=n.name, parent_id=n.parent_id, children=list(n.children))
        for n in model.nodes()
    ]
    random.Random(5).shuffle(shuffled_nodes)
    model2 = TreeModel.from_nodes(shuffled_nodes)
    items = list(sizes.items())
    random.Random(9).shuffle(items)
    assert compute(model, sizes) == compute(model2, dict(items))


# --------------------------------------------------------------- O(n)
def _timed(n: int) -> float:
    rnd = random.Random(n)
    model, _ = build([rnd.randrange(10**9) for _ in range(n - 1)])
    best = float("inf")
    for _ in range(3):
        t0 = time.perf_counter()
        compute(model, {})
        best = min(best, time.perf_counter() - t0)
    return best


def test_scaling_is_roughly_linear() -> None:
    t1 = _timed(2_000)
    t50 = _timed(50_000)
    per_small = t1 / 2_000
    per_large = t50 / 50_000
    # Linear => per-node cost roughly constant; allow generous noise (x4).
    assert per_large < per_small * 4, (t1, t50)


def test_wide_star_scaling_linear() -> None:
    # A parent with many children must not be quadratic in k.
    # Model construction (from_nodes) is itself quadratic in k, so build once
    # per size and time compute() only.
    def star(k: int) -> float:
        model, _ = build([0] * k)
        best = float("inf")
        for _ in range(3):
            t0 = time.perf_counter()
            compute(model, {})
            best = min(best, time.perf_counter() - t0)
        return best

    small = star(1_000)
    large = star(12_000)
    assert large / 12_000 < (small / 1_000) * 4, (small, large)


# ------------------------------------------------------------- architecture
def test_layout_has_no_qt_imports() -> None:
    tree = ast.parse(LAYOUT_PY.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mods = [node.module or ""]
        else:
            continue
        for mod in mods:
            assert mod.split(".")[0] not in {"PySide6", "PyQt5", "PyQt6", "shiboken6"}
