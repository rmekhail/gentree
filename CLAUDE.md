# Gentree: Genealogy Desktop App (Python)

Desktop app: each person is a box with an editable Unicode name, joined to its parent by a line. Hover a box to **+ Child** or **Edit**. Adding a child relayouts all nodes. The tree is stored as BSON and autosaved on every action.

Full plan: `docs/PLAN.md` (export of the human-reviewed plan; if missing, this file is enough to start). **If this file and PLAN.md disagree, this file wins.**

## Locked decisions
- The tree is **strictly single-parent** (rooted tree). No spouses, no multiple parents, no GEDCOM, photos, dates, printing. Do not add them.
- Python 3.11+, **PySide6** (`QGraphicsView`/`QGraphicsScene`), BSON via `bson` from `pymongo`, file extension `.gtree`.
- `core/` has **no Qt imports**. UI lives in `ui/`.
- Positions are derived by the layout engine, never authoritative in the file.

## Package layout (follow exactly)
```
src/gentree/
  __main__.py  app.py  controller.py
  core/  model.py commands.py layout.py schema.py codec.py persistence.py
  ui/    main_window.py tree_view.py tree_scene.py node_item.py edge_item.py theme.py
tests/
  core/ test_model.py test_layout.py test_schema_codec.py test_persistence.py
  ui/   test_node_item.py test_workflow.py
  fixtures/unicode_names.json
docs/decisions.md
```

## Core rules for every change
1. Every state mutation goes through a `Command`, then the single pipeline: `Command.execute -> TreeModel.changed -> LayoutEngine.compute -> TreeScene.sync (redraw) -> AutosaveService.request_save(snapshot)`. Never call redraw or save from anywhere else.
2. Type hints everywhere; dataclasses for plain data; no global mutable state.
3. Fonts and colors only in `ui/theme.py`.
4. Tests are written alongside each milestone, not at the end.
5. If a requirement is ambiguous, choose the simplest behavior consistent with this file and record it in `docs/decisions.md`.
6. Never implement out-of-scope features.
7. After each milestone run `ruff check`, `mypy src`, `pytest` (UI tests with `QT_QPA_PLATFORM=offscreen`) and fix before moving on. Commit once per milestone: `M<n>: <title>`.

## Key specs
**Node:** `id` (uuid4 str), `name` (any Unicode, newlines allowed, stored verbatim, no normalization), `parent_id` (None only for root), `children` (ordered ids), runtime-only `x,y,w,h`. New document = one empty root node, placed in edit mode. Invariants: one root, no cycles, consistent children/parent_id, unique ids.

**File (BSON top-level doc):** `format:"gentree"`, `version:1`, `app_version`, `title`, `created`, `modified` (ISO-8601 strings), `root_id`, `nodes:[{id,name,parent_id,order}]`, `view:{zoom,center_x,center_y}`. Validate on load (format, version, single root, resolvable parents, no cycles, unique ids); raise `InvalidTreeFile` with a readable message; never partially load. Newer major version opens read-only with a warning. `Codec` protocol with `BsonCodec`.

**Layout:** top-down tidy tree. `subtree_w(n) = max(n.w, sum(subtree_w(children)) + h_gap*(k-1))`; parent centered over children; y per level uses the tallest box on that level. Defaults: `h_gap=32, v_gap=72, min_box_w=140, min_box_h=56, padding=12`, max box width 320. Pure and deterministic: `compute(model, sizes, config) -> dict[id,(x,y)]`. Guarantees: no overlap, sibling order kept, parent x = midpoint of first/last child centers, O(n).

**UI:** `NodeItem` = rounded rect (r=8) + `QGraphicsTextItem`, auto text direction (RTL ok), root has accent border. Hover shows an overlay child item with **+ Child** (below, centered) and **Edit** (top-right); 150 ms hide timer; buttons counter-scale with zoom. Keyboard: Tab = add child, F2/Enter = edit, Esc = clear. Edit commits on Enter or focus loss, Shift+Enter = newline, Esc cancels. Edges are orthogonal elbows (bottom-center to top-center), below nodes. Add child animates existing nodes to new positions (150 ms), cosmetic only. Pan (middle mouse / space+drag), zoom Ctrl+wheel 0.2x to 3x, Fit = Ctrl+0.

**Autosave:** snapshot on the UI thread, written by one background worker, latest-wins coalescing, atomic write (`.tmp` + fsync + `os.replace`), `.bak` rotated once per session, flush on exit (5 s timeout), retry 3x with backoff, status bar indicator. Untitled docs autosave to `QStandardPaths.AppDataLocation/untitled.gtree`; Save As moves to the chosen path. Lock file `<file>.lock`; a second instance opens read-only. Undo/redo (200 entries) goes through the same pipeline.

## Milestones (do in order)
| # | Title | Acceptance |
|---|---|---|
| M0 | Scaffold | `pyproject.toml`, skeleton, ruff/mypy/pytest config; `python -m gentree` opens a blank window; pytest runs |
| M1 | Core model | Node, TreeModel, observers, invariants, commands, undo stack; `test_model.py` passes; no Qt in `core/` |
| M2 | Schema + BSON codec | validation, migrations scaffold; Unicode round-trips (Arabic, Hebrew, CJK, Cyrillic, Devanagari, combining marks, ZWJ emoji, newlines) and corrupt-file tests pass |
| M3 | Layout engine | property tests: no overlap, centering, order, determinism |
| M4 | Static rendering | scene/node/edge/view; 50-node fixture draws with no overlaps; Unicode and RTL render; zoom/pan/fit |
| M5 | Hover + add child | overlay, **+ Child**, relayout + animation, auto-scroll, new node enters edit mode |
| M6 | In-place edit | **Edit**, commit/cancel, re-measure + relayout, persisted |
| M7 | Autosave | service, atomic write, backup, flush on exit, status indicator; every action yields a valid file; kill test leaves loadable file |
| M8 | File management | New, Open, Save As, recent files, untitled flow, lock file, graceful errors |
| M9 | Undo/redo + polish | undo/redo through pipeline, shortcuts, theme, animation toggle |
| M10 | Hardening + packaging | 2,000 nodes: <50 ms layout+sync per add (excluding animation); README; optional PyInstaller spec |

## Working with subagents
- `builder` implements exactly one milestone. `tester` verifies exactly one milestone and never edits `src/`.
- Run `/milestone M<n>` to execute the build, test, fix loop for one milestone (max 3 loops, then stop and report).
- Do not start milestone N+1 until N is green and committed.
