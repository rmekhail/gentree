# Decisions

Ambiguity decisions, recorded per CLAUDE.md rule 5. Newest last.

## M0: Scaffold
- **Build backend:** hatchling, src layout, package installed editable into `.venv`
  (`pip install -e .`). `pytest` also sets `pythonpath = ["src"]` so tests run without install.
- **Headless UI tests:** `tests/conftest.py` sets `QT_QPA_PLATFORM=offscreen` (via `setdefault`)
  before any Qt import; pytest-qt is pinned to `qt_api = "pyside6"`.
- **Typing:** mypy runs in `strict` mode on `src`. `bson` (pymongo) has no stubs, so its
  missing imports are ignored.
- **No-Qt-in-core rule:** enforced by an AST test (`tests/core/test_model.py`) rather than a
  linter rule, so it covers every module under `gentree/core/`.
- **Placeholder modules:** modules for later milestones exist as docstring-only stubs so the
  package layout matches CLAUDE.md from the start.

## M1: Core model
- **Change notification:** `TreeModel.changed` is a small Qt-free `Event[TreeChange]`
  (`connect`/`disconnect`/`emit`). Each model primitive emits exactly one `TreeChange`
  (`ADDED`/`REMOVED`/`RENAMED`, with node id, parent id and child index), so every command
  produces exactly one notification and thus one pass through the pipeline.
- **Mutation primitives:** `TreeModel.insert_node`, `remove_leaf`, `set_name` are public so
  `commands.py` can call them, but are documented as for `Command` implementations only. All
  other code must go through `UndoStack.push(command)`. Primitives validate fully before
  mutating, so a failed command leaves the model untouched and emits nothing.
- **Commands:** `AddChildCommand(parent_id, name="", index=None, node_id=None)` and
  `RenameCommand(node_id, new_name)`. The new child's uuid4 is fixed at construction so redo
  recreates the same id. Undo of Add Child removes the leaf (fails if it somehow has children).
- **No delete command:** removing people is not in the spec, so there is no user-facing delete;
  `remove_leaf` exists only to undo Add Child.
- **No-op rename:** renaming to an identical string (exact code-point comparison, no
  normalization, so `é` != `é`) is not recorded and emits no change, so it causes no
  relayout or save. `UndoStack.push` returns `False` in that case.
- **Undo stack:** linear, capped at 200 (oldest dropped); push clears redo; a failed push keeps
  redo history; a failed undo/redo leaves the command where it was.
- **Ids:** generated ids are uuid4 strings. The model only requires ids to be non-empty, unique
  strings; strict uuid4 format checking of loaded files is left to schema validation (M2).
- **Names:** any `str` is accepted and stored verbatim (empty, whitespace, `\r\n`, newlines,
  RTL, combining marks, ZWJ emoji). Non-`str` names raise `TypeError`. Encodability concerns
  (e.g. lone surrogates) are the codec's job (M2).
- **Observer errors:** exceptions raised by observers propagate to the caller (fail loud);
  later pipeline stages are expected not to raise.
- **Runtime geometry:** `Node.x/y/w/h` exist as runtime-only caches, excluded from equality and
  repr, never authoritative; the layout API (M3) returns positions as a dict.
- **`TreeModel.from_nodes`:** validated constructor (copies input, raises `TreeInvariantError`
  without partial construction). Provided as the hook the schema/codec layer will build on.

## M2: Schema + BSON codec
- **Split of responsibilities:** `schema.py` owns the file shape (`dump_document` -> plain
  `FileDict` snapshot, `load_document` -> validated `TreeDocument`) and migrations; `codec.py`
  only converts `FileDict` <-> bytes (`Codec` protocol, `BsonCodec`), plus the convenience
  wrappers `encode_document`/`decode_document`. This lets M7 snapshot on the UI thread
  (`dump_document`) and encode on the worker (`codec.encode`).
- **`TreeDocument`:** dataclass holding the `TreeModel` plus `title`, `created`, `modified`,
  `app_version`, `view: ViewState`, and the non-persisted `read_only`/`warnings`.
  `TreeDocument.new()` = one empty root, title "Untitled". Timestamps are UTC ISO-8601 with
  seconds precision. Updating `modified` on save is left to the save path (M7).
- **`app_version`:** on load the file's value is kept on the document; on save the running
  app's version is always written.
- **`order`:** a node's index in its parent's children (root: 0). On load siblings are sorted
  by `order`; gaps are allowed, duplicates among siblings, negatives and non-integers are
  errors. The position of entries in the `nodes` list is irrelevant.
- **Ids:** loaded ids must be uuid4 in canonical lowercase hyphenated form (`str(UUID(x)) == x`
  and version 4); anything else is `InvalidTreeFile`.
- **Strict vs lenient fields:** `format`, `version`, `root_id`, `nodes` and every node field
  are required. `app_version`, `title`, `created`, `modified`, `view` (and each view key)
  default if missing, but are errors if present with the wrong type or an invalid value
  (non-ISO timestamp, non-finite or non-positive zoom). Zoom is not clamped here (UI concern).
  `root_id` must equal the single node with `parent_id: None`. An empty `nodes` list is
  invalid. Unknown fields are ignored and not preserved on re-save.
- **Versions:** `version` must be an integer >= 1 (bools rejected). Older versions run through
  `MIGRATIONS[n]` (n -> n+1, empty at v1). A version greater than `CURRENT_VERSION` is treated
  as a newer major version: it is validated with the current rules and, if valid, opened with
  `read_only=True` and a warning; if invalid it fails like any other file.
- **Errors:** every load problem raises `InvalidTreeFile` (name fixed by spec, so ruff N818 is
  suppressed) with a user-readable sentence; BSON-level failures (truncation, bad UTF-8,
  trailing bytes, garbage) collapse into one "damaged or not a Gentree file" message. All
  validation happens before the model is built, so nothing is partially loaded.
- **Unencodable names:** the model still accepts any `str` (M1); names or titles with lone
  surrogates make `dump_document`/`BsonCodec.encode` raise `TreeEncodeError` (a `ValueError`).
  Normal UI input cannot produce them; M6/M7 should surface the error rather than crash.
- **NUL characters** in names round-trip (BSON strings are length-prefixed).

## M3: Layout engine
- **Coordinates:** `compute` returns the **top-left corner** of each box (scene units, y down).
  The tree's leftmost box edge is at x = 0 and the root's top is at y = 0.
- **Sizes:** `sizes` maps ids to *box* sizes measured by the UI; missing ids use the minimum
  box, extra ids are ignored. Every size goes through `clamp_size` (width clamped to
  [140, 320], height at least 56), so the UI must draw boxes with `clamp_size`'d sizes.
  `box_size_for_content(text_w, text_h)` adds `padding` on each side and clamps; the UI
  should wrap text at `max_box_w - 2 * padding`. `max_box_w` lives in `LayoutConfig`.
- **No contour compaction:** each subtree owns a horizontal band, sibling bands are `h_gap`
  apart, so boxes never overlap (simplest O(n) algorithm; it follows the `subtree_w`
  formula except for the per-parent overhang described in the next bullet).
- **Divergence from the literal `subtree_w` formula (intended):** the engine tracks each
  subtree's left/right extent around the node centre instead of a single width. When a
  parent wider than its children's centre span sits over children of unequal widths,
  centring it on the midpoint of its first/last child centres makes its box overhang one
  side of the children's band, and the subtree grows on that side. Example within default
  bounds: a 320-wide root over leaves 140 and 150 spans 323.5 instead of 322 (root centre
  158.5, overhang 1.5 on the left).
  - **Per-parent bound:** for each parent,
    `span - max(w, sum(children's actual spans) + h_gap*(k-1))`
    is at most `(max_box_w - 2*min_box_w - h_gap)/2`, which is 4 with the defaults. This is
    an upper bound, not tight (the largest value observed with the defaults is 2.0). It is
    measured against the children's *actual* spans, not against the recursive formula.
  - **No whole-tree bound:** across the tree, the excess over the literal recursive
    `subtree_w` formula accumulates once per overhanging parent, so it is unbounded in
    total. For example, a root with k children, each a 320-wide parent over leaves 140 and
    148, exceeds the recursive formula by 2*k.
  - **Guarantees kept:** no overlap, full `h_gap` between sibling subtrees, parent x =
    midpoint of first/last child centres, and sibling order all hold in every case.
  - **Reason:** these explicit spec guarantees win over the width formula. Honouring the
    literal width would force either off-centre parents or neighbour gaps narrower than
    `h_gap`.
- **Rows:** top-aligned. Each row is as tall as its tallest box; the next row starts `v_gap`
  below it. Nodes in a row share the same y.
- **Implementation:** iterative (pre-order list, reversed for post-order), so deep trees
  (3,000+ levels) do not hit the recursion limit. `compute` mutates nothing; `Node.x/y/w/h`
  are left for the UI to fill.

## M3 fixes
- `TreeModel.check_invariants` checks "listed in parent's children" with a set of all
  listed ids. This is equivalent because an earlier loop ensures every listed child points
  back at the parent that lists it. It is O(n) instead of O(k^2) per parent.
- `dump_document` derives `order` from `enumerate(children)` during the pre-order walk
  instead of `list.index`, so it is O(n) for wide parents.

## M4: Static rendering
- **Pipeline wiring:** `Controller` (in `controller.py`) is the only subscriber to
  `TreeModel.changed`. Each change runs `TreeScene.measure(model)` (create/update items and
  return box sizes), then `layout.compute`, then fills the nodes' runtime `x/y/w/h` caches,
  then `TreeScene.sync(model, positions)`, then `_request_save()`. `_request_save()` is the
  marked M7 autosave hook and is a no-op for now. All user actions go through
  `Controller.push(command)`. The initial draw and `set_document` run layout and sync
  without the save hook, because they are not mutations.
- **Measuring is a scene step:** text measurement needs Qt, so the scene measures before
  layout. `NodeItem` measures its `QTextDocument` (natural width rounded up, wrapping at
  `max_box_w - 2*padding`) and stores `box_size_for_content(...)` as its box size. The
  scene draws each box at exactly that size and the layout receives the same numbers, so
  scene geometry equals the layout's assumptions. Text is laid out across the box's inner
  width (centred) and centred vertically. Labels are only re-measured when the name
  changes.
- **Text direction:** the document's default `QTextOption` uses `LayoutDirectionAuto`, so
  direction is detected per paragraph (mixed LTR/RTL lines work). Text is plain
  (`setPlainText`); the model keeps the name verbatim, and display is the only place Qt
  may treat `\r\n` differently.
- **Empty names** draw an empty minimum box (no placeholder text). Placeholder or edit
  behaviour belongs to M5/M6.
- **Edges:** each child has one `EdgeItem` (z = 0; nodes use z = 1). The route goes from the
  parent's bottom-centre down to a bus line `v_gap/2` above the child row, across, then down
  to the child's top-centre. Siblings share the bus line, and it never crosses a box because
  rows are spaced by `v_gap` below the tallest box.
- **Stage errors are isolated in the controller** (M1 carry-over). Exceptions raised by
  measure, layout, sync or save inside `model.changed` are caught by the controller, logged
  with `logging.exception`, and stored in `Controller.last_error`. They never propagate into
  the command, so a command that mutated the model is always recorded on the undo stack and
  can be undone, and the model stays valid. The next successful run redraws everything from
  the model. `core/` is unchanged; `Event.emit` still fails loudly for other observers.
- **Read-only documents** (newer file version, M2): `Controller.push` refuses commands and
  returns False. Read-only status UI is left for M8.
- **Zoom:** the factor is clamped to [0.2, 3] for Ctrl+wheel (1.15x per notch, anchored
  under the cursor), `set_zoom`, and views restored from a file (`apply_view_state`; NaN or
  non-positive values become 1.0). The constants live in `tree_view.py` because they are not
  fonts or colours.
- **Fit (Ctrl+0):** fits the content plus a 24-unit margin. The zoom is clamped to
  [0.2, 1.0], so Fit never magnifies a small tree; a tree too big for 0.2x is centred at
  0.2x. It is a `QAction` in a View menu on the main window.
- **Pan:** middle-button drag, or left drag while Space is held, moves the scrollbars. The
  view's scene rect is the content extended by one viewport on every side, so even a small
  tree can be panned. Space state resets on focus loss.
- **Initial viewport:** a new document is centred on its content. A document passed to
  `MainWindow(document)` restores its saved `view` (zoom clamped). Both are applied
  synchronously in the constructor; the resize anchor is the view centre, so they survive
  the first layout. Writing the current viewport back into `TreeDocument.view` is left to
  M7/M8 (saving).
- **Naming:** the `NodeItem` label setter is `set_label`, not `set_name`, so the AST guard
  against model mutation primitives outside commands stays meaningful.

## M5: Hover + add child
- **Overlay:** each `NodeItem` accepts hover events and lazily creates a `HoverOverlay` child
  item on first hover (so unhovered nodes carry no extra items, which matters for M10's 2,000
  nodes). The overlay holds two `OverlayButton`s: **+ Child**, centred `BUTTON_GAP` (4 px)
  below the box's bottom edge, and **Edit**, centred on the box's top-right corner. Leaving
  the box starts a 150 ms single-shot hide timer; entering the box or one of its buttons
  (Qt also sends hover-enter to the button's ancestors) stops it. While the overlay is shown
  the node's z goes from 1 to 2 so the buttons draw above neighbouring boxes.
- **Counter-scaling:** buttons use `ItemIgnoresTransformations`, so their size is in device
  pixels at every zoom (0.2x to 3x) while their anchor points follow the box. Button sizes,
  gap, fonts and colours are in `theme.py`.
- **Requests, not mutations:** buttons call the node's `NodeHost` (the scene), which emits
  `TreeScene.add_child_requested(id)` / `edit_requested(id)`. `MainWindow` handles them; only
  `Controller.add_child` / `Controller.push` change the model.
- **Add Child flow (`MainWindow.add_child`):** `Controller.add_child(parent_id)` pushes an
  `AddChildCommand(parent_id)` (empty name, appended last) inside
  `TreeScene.animate_moves()`, so it runs the normal pipeline exactly once. Then the new node
  is selected, scrolled into view and put into edit mode. Read-only documents refuse it
  (`add_child` returns None, nothing else happens).
- **Animation is cosmetic:** `sync` always sets `pos()` to the layout's final position. Only
  syncs inside `animate_moves()` (that is, UI Add Child) animate, and only when
  `TreeScene.animations_enabled` is True (the M9 toggle will set it). A node that moved gets
  a translation transform from its old drawn place that decays to zero over 150 ms
  (`QVariantAnimation`, OutCubic). Edges are redrawn from the drawn boxes, but
  `EdgeItem.points` always reports the final route. New nodes appear at their final place.
  A sync during a running animation starts from the currently drawn positions. Programmatic
  pushes, undo/redo and renames do not animate. `content_rect()` is the union of node boxes
  at their final positions, not `itemsBoundingRect()`, so the transient offsets and the
  hover buttons never change the scene extent.
- **Auto-scroll:** `TreeView.ensure_node_visible(id)` uses `ensureVisible` on the box's final
  rectangle with a 24 px margin. It scrolls but never zooms.
- **Selection:** nodes are `ItemIsSelectable` (not movable). A click selects one node and
  clicking empty space clears the selection (Qt defaults). Esc clears the selection when no
  node is being edited. A selected node draws a `theme.selection_border()` pen instead of
  its normal or root border. After Add Child the new node is the only selected node.
- **Tab:** `TreeView.event` turns an unmodified Tab into `add_child_key`, before Qt's focus
  chain or an editing text item sees it. `MainWindow.add_child_to_selection` adds a child to
  the selected node only if exactly one node is selected; otherwise it does nothing. Tab
  works while a node is being edited: the new child is added under the selected (edited)
  node, so repeated Tab builds a chain.
- **Edit-mode boundary (M5 vs M6):** M5 provides only the hook. `TreeScene.begin_edit(id)`
  (single editing node) and `NodeItem.begin_edit()` make the label a focused
  `TextEditorInteraction` editor with all text selected. `end_edit()` returns to
  `NoTextInteraction` and restores the displayed text from the model; nothing is committed.
  Starting another edit (for example by adding another child) ends the previous one this
  way. Enter/focus-loss commit, Shift+Enter newline, Esc cancel, F2/Enter to start editing,
  and putting a new document's root into edit mode are all M6. The **Edit** button already
  calls the same hook (`MainWindow.edit_node`: select and begin edit, no mutation).
- **Test infrastructure:** `tests/conftest.py` has an autouse fixture that fails any test
  whose controller logs `pipeline stage failed`. Tests that inject stage errors on purpose
  are marked `@pytest.mark.pipeline_errors_expected` (registered in `pyproject.toml`).
  A second autouse fixture repairs the Qt event loop when an earlier test left a stale
  application quit behind. Calling the real `app.main()` inside a test, then closing its
  window and calling `quit()`, makes every later `QEventLoop.exec` (`qtbot.wait`) return at
  once, which silently stops timers and animations in all later tests.

## M6: In-place edit
- **Starting an edit:** the **Edit** button, or F2/Enter/keypad Enter with exactly one node
  selected and nothing being edited (`TreeView.edit_key` -> `MainWindow.edit_selection`).
  Editing always selects the node and focuses its label with all text selected. A window
  created without a document (a new document) puts its empty root into edit mode
  (selected) right away. A window given a document (loaded) does not. Read-only documents
  never enter edit mode (`MainWindow.edit_node` refuses).
- **Editor:** the label is a `NameEditor` (a `QGraphicsTextItem` subclass). In edit mode:
  Enter or keypad Enter (without Shift) commits, Shift+Enter inserts `"\n"`, Esc cancels.
  The box is not resized while typing. Text wraps at the box's inner width and may grow
  past the box until the commit re-measures it.
- **Focus loss commits:** clicking empty space, another node or a button, starting another
  edit, and Add Child (button or Tab) all commit the current edit first. Tab therefore
  commits the edited name, then adds a child under that node, two undo entries in that
  order. **Any** focus loss commits, including window deactivation
  (`ActiveWindowFocusReason`) and popups (`PopupFocusReason`). CLAUDE.md says "Edit commits
  on Enter or focus loss" without exceptions, and an earlier exemption let typed text be
  lost when the window closed. `MainWindow.closeEvent` also commits an open edit before
  closing, so closing or quitting never drops typed text (the M7 flush must run after this
  commit).
- **Button clicks survive relayout:** a press on an overlay button may commit an edit and
  relayout synchronously, moving the button before the press or release is delivered.
  `OverlayButton` latches its on-screen rectangle at press time (centred on the press point
  if the button already moved) and tests the release against that rectangle. A click on
  **+ Child** or **Edit** therefore acts exactly once for the node it was pressed on, and a
  release far away still cancels.
- **Commit path:** `TreeScene.commit_edit()` reads the edited text, leaves edit mode and, if
  the text differs from the label, emits `rename_requested(id, text)`. `MainWindow.rename_node`
  calls `Controller.rename(id, text)`, which pushes a `RenameCommand`, so the normal pipeline
  re-measures, relayouts and (from M7) saves. An unchanged name is a no-op: no pipeline run
  and no undo entry. Undo/redo of a rename restore name, box size and layout.
- **Verbatim names:** no trimming and no normalization. A trailing newline from
  Shift+Enter is kept. The editor text is read with `QTextDocument.toRawText()`, with only
  the paragraph separator (U+2029) mapped to `"\n"`. No-break spaces and U+2028 survive,
  which `toPlainText` would not guarantee. If the user did not change the editor text, the
  model's original name is kept exactly, so committing an untouched `"a\r\nb"` or a name
  containing U+2029 does not rewrite it. Only edited names take the editor's form, where a
  line break is `"\n"`.
- **Unencodable names:** `Controller.rename` first calls the new
  `schema.check_encodable(name)`. A name that could not be saved (lone surrogates) raises
  `TreeEncodeError` before any command runs. `MainWindow.rename_node` catches it, leaves the
  model unchanged and shows "Name not changed: ..." in the status bar for 8 s. The edit has
  already ended and the display shows the old name again. In practice Qt drops lone
  surrogates from typed text, so this is a safety net for programmatic input.
- **Persistence:** autosave is M7. Tests check that a committed name survives
  `encode_document`/`decode_document` exactly.

## M7: Autosave
- **No Qt in the service:** `core/persistence.py` uses one plain `threading.Thread` per
  `AutosaveService`, coordinated by a `threading.Condition`. It reports status through an
  `on_status(SaveEvent)` callback on the worker thread. The Qt side lives in `ui/`:
  `MainWindow` passes `SaveStatusBridge.post`, which emits a Qt signal, so the status label
  is updated on the UI thread through a queued connection.
- **Pipeline:** `Controller._request_save` is still the only place a save is requested. On
  the UI thread it sets `document.modified = utc_now_iso()`, copies the current viewport
  into `document.view` (`view_state` provider, so the saved view is the view at the last
  action; panning or zooming alone does not save), takes `dump_document(...)` and calls
  `AutosaveService.request_save(snapshot)`. If the snapshot cannot be encoded
  (`TreeEncodeError`, only possible for programmatic names, see M6), the service reports a
  failed save; nothing is raised into the pipeline. A `Controller` without a service (tests,
  `MainWindow()` without `autosave_path`) never saves. Opening a document does not save.
- **Worker:** latest-wins. Only the newest pending snapshot is kept, and a request arriving
  while a write is in progress is written next. Encoding happens on the worker. I/O errors
  (`OSError`) are retried 3 times after the first attempt (4 attempts in all), with
  backoff of 0.2, 0.4 and 0.8 s. A newer snapshot arriving during the backoff supersedes the
  failing one. Encode errors and unexpected exceptions are not retried: they are reported
  as `FAILED` and the worker keeps running.
- **Atomic write:** write `<file>.tmp`, flush and fsync it, `os.replace` it over the target,
  then fsync the directory. The directory fsync is skipped silently where the OS or file
  system does not support it, which includes Windows. Missing parent directories are
  created on the first write.
- **Backup:** once per session (per `AutosaveService`), just before the first overwrite,
  the existing file is copied atomically to `<file>.bak`. A file that does not exist yet
  produces no `.bak`.
- **Exit:** `MainWindow.finish()` runs from `closeEvent` (and again after `app.exec()`
  returns, as a safety net). It commits an open edit first, so its rename is part of what
  gets flushed, then calls `Controller.shutdown(5.0)`, which flushes and stops the worker
  with a 5 s timeout. `finish()` is idempotent. A save request after shutdown is ignored and
  logged.
- **Status bar:** a permanent label shows "Saving…", "Saved" (the tooltip is the path) or
  "Save failed" (the tooltip is the error). A failure stays visible, even while later
  attempts are running, until a save succeeds. Without autosave it shows "Autosave off".
- **Untitled documents:** `app.untitled_path()` resolves
  `QStandardPaths.AppDataLocation/untitled.gtree` in the app layer and passes it to
  `MainWindow(autosave_path=...)`. To avoid overwriting the previous session's untitled work
  on start-up, `app.main` reopens that file if it loads (`load_untitled`). Otherwise
  (missing or invalid file) it starts a new document, and the `.bak` rotation keeps a copy
  of any invalid file. Save As, Open, lock files and recent files are M8. Read-only
  documents get no autosave service.
- **Tests:** `pytest_configure` enables `QStandardPaths.setTestModeEnabled(True)`, and every
  test that writes passes a `tmp_path` path explicitly. The kill test runs a writer
  subprocess against a `tmp_path` file, SIGKILLs it at random moments six times, and
  checks that the file and `.bak` always load and pass the invariants.
- **`GENTREE_DATA_DIR` (M7 fix):** if this environment variable is set, `app.data_dir()`
  and therefore `untitled_path()` use it instead of `QStandardPaths.AppDataLocation`. It is
  a hook for tests and portable runs, not a user-facing setting. `tests/conftest.py`
  (`pytest_configure`) points it at a fresh temporary directory, so in-process `main()` and
  every subprocess that inherits the environment stay away from real user data. The
  `python -m gentree` subprocess test also sets it to its own `tmp_path` and asserts that
  the resolved path is inside it and that nothing was written. HOME/XDG redirection is not
  used because it does not affect macOS `AppDataLocation`.

## M8: File management
- **File menu:** New (Ctrl+N), Open… (Ctrl+O), Open Recent (submenu), Save (Ctrl+S) and
  Save As… (Ctrl+Shift+S). Everything is autosaved, so **Save** commits an open edit,
  writes now and confirms in the status bar. For an untitled or read-only tree, Save
  runs Save As instead.
- **Document location:** `MainWindow(document, autosave_path=..., untitled_path=...,
  recent=..., dialogs=...)`. `autosave_path` is the file the document lives in.
  `untitled_path` (passed in by `app.main`) marks the untitled file. Without it, New makes
  an unsaved in-memory tree (used only in tests).
- **Switching documents** (New, Open, a recent file): commit any open edit, flush and stop
  the old autosave (`Controller.shutdown`), release the old lock, take the new lock, create
  a new `AutosaveService` (a fresh `.bak` session), then `Controller.set_document(doc,
  autosave)`, which gives a fresh undo history and a full redraw. Switching does not save.
  Opening the file that is already open does nothing.
- **Save As:** commit the open edit, lock the target (refused if another instance holds
  it), then `Controller.move_autosave(new_service)`. That writes the current state through
  the normal pipeline (`save_now` runs `_run_pipeline(save=True)`, so `_request_save`
  stays the only place a save is requested) and waits for it. On success the old service
  is stopped and later actions autosave to the new file. The document title becomes the
  file stem, and undo history is kept. On failure (after the 3 retries) the old path, lock
  and service stay in charge and an error is shown. A `.gtree` extension is appended when
  missing.
  - **Untitled file after Save As:** when the untitled tree is saved under a name,
    `untitled.gtree` is deleted so the next launch starts fresh; its `.bak` stays. Only the
    instance that holds the untitled lock deletes it. A read-only second instance that
    uses Save As never removes the other instance's file.
- **New:** creates a blank tree at the untitled path and writes it immediately, so the
  file matches what is shown. If the current tree is a non-blank untitled tree, the user
  is asked first, and the discarded content survives once in `untitled.gtree.bak` (the new
  session's backup). New from a named file asks nothing; that file is already saved.
- **Lock files:** `QLockFile` on `<file>.lock` lives in the UI layer (`try_lock` in
  `main_window.py`), and `persistence.lock_path_for` names the file.
  - `setStaleLockTime(0)` turns off age-based staleness, so a long session never loses its
    lock. A lock is stale only when the process recorded in it is gone, which QLockFile
    checks via PID and hostname. A crashed instance's lock is therefore taken over
    automatically.
  - The lock is released on close (`finish`), on switching and after Save As.
  - If the lock is held by another instance, the document opens **read-only**: no edits, no
    autosave, no lock held. A permanent status-bar label explains why and the title gets
    ` [Read-only]`. Opening such a file through Open or a recent file also shows a warning
    dialog.
  - At start-up (`app.main` reopening `untitled.gtree`) there is no modal dialog, only the
    label and the title. If the untitled file's folder cannot be created or written, the
    tree is read-only with its own reason.
  - Save As from a lock-read-only tree writes a writable copy elsewhere.
- **Newer file versions** (M2: `read_only` plus a warning) open read-only with a warning.
  No lock is taken and the file is never written. Save As is refused, because this version
  would drop data it does not understand.
- **Errors:** Open reads and validates the file before anything changes. Missing files,
  permission errors, other `OSError`s and `InvalidTreeFile` show a readable error and leave
  the current document, lock, autosave and undo history untouched. A missing file is also
  removed from the recent list.
- **Recent files:** `core.persistence.RecentFiles`, stored as JSON in
  `data_dir()/recent.json` rather than in QSettings, so `GENTREE_DATA_DIR` isolates it and
  tests never touch the user's settings. Paths are absolute and newest first, re-opening
  moves an entry to the front, and the list is capped at 10. Entries whose file is gone are
  pruned when the menu is shown. An unreadable store starts empty, and write errors are
  logged, never raised. Only named files are listed (never the untitled file).
- **Dialogs:** all modal dialogs go through a `FileDialogs` object (`QFileDialog` and
  `QMessageBox` by default). Tests inject a scripted fake, so no real dialog is ever shown.
- **Stale save status (M8 fix):** the status indicator ignores `SaveEvent`s whose path is
  not the current autosave service's path. Events from a previous document's service that
  were still queued after a switch therefore no longer mark the new document as failed.
  When a switch's final flush of the old document fails or times out, the problem is
  reported once, naming the old file, as a 15 s status-bar message (also kept in
  `MainWindow.last_switch_problem`). The new document's indicator starts clean.
- **Save As onto the current path (M8 fix):** `save_as` never calls `save()` or `save_as()`
  again, so one user action shows at most one dialog. If the chosen path is the current
  file: a writable named tree is written immediately. The untitled file is refused ("That
  is where untitled trees are kept. Choose a different location."). A read-only tree's own
  path is refused as well. `save()` on an untitled or read-only tree still opens Save As
  exactly once.

## M9: Undo/redo + polish
- **History notification:** `UndoStack.changed` (a Qt-free `Event[UndoStack]`) fires after
  every successful push, undo, redo and clear, after the model's own `changed`, so after the
  pipeline. No-ops and failures do not fire it. `Controller.history_changed` forwards the
  current stack's event and also fires on `set_document`, when the stack is replaced.
  `Controller.undo()/redo()/can_undo()/can_redo()/undo_text/redo_text` are the UI's only
  access; read-only documents report nothing to undo or redo and refuse both.
- **Edit menu:** Undo (`QKeySequence.StandardKey.Undo`, Ctrl+Z) and Redo (Ctrl+Shift+Z and
  Ctrl+Y). Each is enabled only when possible, and its text names the command ("Undo Add
  Child", "Redo Rename"). Undo/redo run the stack, so every step goes through the single
  pipeline (relayout, sync, autosave). The 200-entry cap is the stack's.
- **Undo/redo while editing:** both commit the open edit first. Undo then reverts the latest
  command: if the name had been changed, that is the rename just committed, so the typing
  is reverted and Redo brings it back. While a *changed* name is being edited, Undo is
  enabled and reads "Undo Rename". The scene's `editing_changed` signal also fires on every
  edit keystroke so the action state stays current. To let Ctrl+Z/Ctrl+Shift+Z/Ctrl+Y
  reach the window's actions instead of the text editor's own per-keystroke undo,
  `NameEditor` declines those keys in `ShortcutOverride`. If the window action is disabled
  (nothing to undo and no change), the editor keeps its local undo. Redo while editing
  commits first, which clears the redo history, so it then does nothing.
- **Animation toggle:** View > Animate Changes (checkable, on by default) sets
  `TreeScene.animations_enabled`. Turning it off finishes a running animation at once. The
  choice is stored as `{"animations": bool}` in `data_dir()/preferences.json`
  (`core.persistence.Preferences`, JSON like `recent.json`, not QSettings), so
  `GENTREE_DATA_DIR` isolates it. Unknown keys are kept, an unreadable store gives the
  defaults, and write errors are only logged.
- **Viewport saved when leaving a document:** before closing (`finish`) or switching
  documents, if the **user** changed the view (zoom, pan, scroll-bar action or Fit;
  `TreeView.view_changed_by_user`) and the view differs from the one the file holds (zoom
  by a relative 1e-6, centre by 1 scene unit), the document is saved once through the
  pipeline. The reference is the view *as applied* when the document was shown, recorded
  after the stored zoom or centre has been clamped. Once something has been saved, the
  reference is the view stamped by that save. Layout changes, window resizes and clamping
  never count, so closing an untouched file never rewrites it (M9 fix).
  This only happens for a writable document whose file already exists (opened, reopened,
  saved before, or written by New/Save As). A view change alone never creates a file, so a
  fresh untitled window that was only panned leaves nothing behind. An unchanged view
  causes no write.
- **Same file through another path:** Open and Save As compare paths with
  `persistence.same_file` (`os.path.samefile`, falling back to resolved paths). A
  case-variant or symlinked path of the open file is treated as already open, instead of
  being opened read-only as "open in another window".
- **Theme:** no visual changes were needed. Fonts and colours are still defined only in
  `theme.py`.
- **Keyboard shortcuts (complete list):** Tab: add a child to the selected node (commits an
  open edit first). F2 or Enter: edit the selected node. While editing: Enter commits,
  Shift+Enter inserts a newline, Esc cancels. Esc when not editing clears the selection.
  Ctrl+wheel zooms (0.2x to 3x). Middle-drag or Space+drag pans (Space+drag only when not editing). Ctrl+0: Fit. Ctrl+N: New.
  Ctrl+O: Open. Ctrl+S: Save. Ctrl+Shift+S: Save As. Ctrl+Z: Undo. Ctrl+Shift+Z or Ctrl+Y:
  Redo. On macOS, Ctrl means Cmd. Window shortcuts act only in the active window.

## Fix: Space key while editing
- **Space key while editing (fix):** Space while a name is being edited types a space
  (press and release go to the editor). Space+left-drag panning is armed only when no
  name is being edited. Releasing Space always disarms panning, and a left press while
  editing never pans, so an edit started while Space is held does not leave the view in
  pan mode.
- **Action slots (M9 fix):** every `QAction.triggered` connection goes through a lambda
  that drops the `checked` argument. Before this fix, `open_document(path=None)` and
  `save_as(path=None)` received `False` as the path, which crashed in the event loop. The
  regression tests trigger the real actions and shortcuts with
  `qtbot.captureExceptions()`, and one test triggers every action in the window.

## M10: Hardening + packaging
- **Performance target:** Add Child on a 2,000-node tree must take under 50 ms for
  layout and sync. It is measured through the real pipeline: `Controller.push(AddChildCommand)`
  runs measure, layout, runtime geometry, scene sync and the view's scene-rect update. The
  numbers below are medians of 15 adds with Unicode names, macOS, Python 3.14, PySide6 6.12,
  offscreen.

  | shape (2,000 nodes) | before M10 | after M10 | UI Add Child incl. first animation frame |
  |---|---|---|---|
  | wide (all children of root) | 36.9 ms | 6.4 ms | 9.0 ms |
  | deep (a single chain) | 41.3 ms | 16.7 ms | 29.9 ms |
  | balanced (ternary) | 37.3 ms | 6.9 ms | 10.5 ms |
  | random | 40.2 ms (max 65) | 7.6 ms (max 20) | 29.2 ms |

  The UI-thread autosave snapshot (`dump_document`) costs about 2.2 ms per add at 2,000
  nodes. Opening a 2,000-node tree takes about 0.7 to 0.9 s, almost all of it measuring
  2,000 text labels once.
- **Optimisations (no behaviour change):**
  - `TreeScene.sync` keeps plain-float caches of each item's position and each edge's
    route inputs. It calls `setPos` only for nodes that moved and re-routes only edges
    whose parent or child geometry changed. The float work is still O(n), but Qt calls
    are proportional to the number of changes.
  - `content_rect()` is computed once per sync from the same floats, with the same
    arithmetic as uniting the `boundingRect`s, and cached. Before, each sync rebuilt it
    twice with a QRectF union over all nodes.
  - The move animation keeps the list of edges that touch a moving node and redraws only
    those per frame. Finishing an animation with nothing moving is now free; it used to
    walk every edge.
  - `NodeItem` measures text with a single layout at the maximum text width instead of
    an unbounded layout first. The result is identical, because lines that fit are not
    wrapped.
- **Perf test:** `test_add_child_at_2000_nodes_within_budget` (wide, deep, balanced,
  random) asserts that the median of 9 adds is under 50 ms for the pipeline and for the
  snapshot. Current medians leave a 3x to 7x margin, so a loaded machine does not make it
  flaky.
- **Hardening:**
  - **SIGTERM/SIGINT:** `app.main` installs handlers that quit the event loop cleanly, so
    the open edit is committed, the autosave flushed and the lock released. A 200 ms
    timer gives Python a chance to run the handlers; the previous handlers are restored
    afterwards. `app.aboutToQuit` also calls `MainWindow.finish()`. Tested with a real
    subprocess that receives SIGTERM.
  - **Other checks** (tests added; no problems found):
    - very deep trees in the UI (4,000 levels: layout, sync, add, undo, paint; the scene
      code has no recursion);
    - huge names (20,000 characters: unbroken, words, RTL plus many lines);
    - repeated Open/New cycles: at most one autosave worker alive, scene items equal to
      the model, every lock released and no lock files left after closing.
- **Deliberately left:**
  - A single *unbroken* name of about 200,000 characters takes about 6 s to lay out the
    first time (Qt text layout with wrap-anywhere). Names are stored verbatim with no
    length limit, and normal names take microseconds.
  - SIGKILL or a power loss cannot flush. Atomic writes guarantee the file is the last
    completed save (kill test, M7), and the stale lock is taken over on the next start
    (M8).
- **Packaging:** `gentree.spec` (PyInstaller, one-folder build, plus an `.app` bundle on
  macOS) is provided but **not built or tested**. PyInstaller is not a dependency.
  `README.md` documents install, run, shortcuts, the file format, autosave/`.bak`/`.lock`,
  the untitled location, `GENTREE_DATA_DIR`, the checks and the project layout.
