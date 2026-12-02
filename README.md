# Gentree

A small desktop app for drawing a family tree. Each person is a box with an editable
name (any Unicode, including right-to-left scripts, emoji and several lines). Each box
is joined to its parent by a line. Hover a box to add a child or edit the name. The
tree lays itself out again after every change and is saved automatically.

## Scope

- **Single-parent trees only.** There is one root, and every other person has exactly
  one parent.
- **Not supported, on purpose:** spouses, more than one parent, GEDCOM import or export,
  photos, dates and printing.
- Python 3.11+, PySide6 (Qt Graphics View), files stored as BSON (via `pymongo`'s `bson`).

## Install

```sh
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"            # app + test/lint tools; use `pip install -e .` for the app only
```

## Run

```sh
python -m gentree                  # or the `gentree` console script
```

On start-up Gentree reopens your untitled tree from last time, or starts a new tree with
a single empty person ready for typing.

## Using it

| Action | Mouse | Keyboard |
|---|---|---|
| Add a child | hover a box, click **+ Child** | **Tab** (adds to the selected box) |
| Edit a name | hover a box, click **Edit** | **F2** or **Enter** on the selected box |
| Commit a name | click anywhere else | **Enter** |
| New line in a name | | **Shift+Enter** |
| Cancel editing | | **Esc** |
| Select / clear selection | click a box / empty space | **Esc** clears the selection |
| Zoom (0.2x to 3x) | **Ctrl+wheel** | |
| Pan | middle-drag, or **Space**+drag | |
| Fit the tree in the window | View > Fit to Window | **Ctrl+0** |
| Undo / Redo | Edit menu | **Ctrl+Z** / **Ctrl+Shift+Z** or **Ctrl+Y** |
| New / Open / Save / Save As | File menu | **Ctrl+N** / **Ctrl+O** / **Ctrl+S** / **Ctrl+Shift+S** |
| Turn animation on or off | View > Animate Changes | |

On macOS, **Ctrl** means **Cmd**. Undo and Redo commit a name you are editing first.

## Files

- **Format:** `.gtree` files are a single BSON document. They hold `format: "gentree"`,
  `version: 1`, metadata (`app_version`, `title`, `created`, `modified`), `root_id`, the
  people as `{id, name, parent_id, order}`, and the last view (`zoom`, `center_x`,
  `center_y`). Box positions are not stored; they are recalculated on load.
- **Validation:** files are checked completely on load. A damaged or invalid file is
  refused with a readable message, and nothing is half-loaded. Files from a newer
  version open read-only.
- **Autosave:** every action is saved in the background with an atomic write (`.tmp`,
  fsync, rename). Writes that fail are retried 3 times. The status bar shows
  *Saving…*, *Saved* or *Save failed*. Closing the window, quitting, or SIGTERM/SIGINT
  commits any name being edited and finishes saving (waiting at most 5 s).
- **`<file>.bak`:** a copy of the file as it was before this session's first save.
- **`<file>.lock`:** stops two Gentree windows from writing the same file. A second
  window opens it read-only and says so in the status bar and title. A lock left
  behind by a crashed process is detected and taken over automatically.
- **Untitled trees:** saved as `untitled.gtree` in the app-data folder
  (`QStandardPaths.AppDataLocation`, for example
  `~/Library/Application Support/Gentree` on macOS). *Save As* moves the tree to the
  file you choose, and the next launch starts with a fresh untitled tree. The recent
  files list (`recent.json`) and preferences (`preferences.json`) are stored in the same
  folder.
- **`GENTREE_DATA_DIR`:** if this environment variable is set, it replaces the app-data
  folder. It is meant for tests and portable runs, not as a user setting.

## Development

All three checks must pass before a change is committed. UI tests run headless
(`QT_QPA_PLATFORM=offscreen` is set in `tests/conftest.py`). Tests never touch your real
app-data folder: the test session points `GENTREE_DATA_DIR` at a temporary directory.

```sh
ruff check . && ruff format --check .
mypy src
pytest -q
```

`tests/ui/test_workflow.py::test_add_child_at_2000_nodes_within_budget` checks the
performance target: Add Child on a 2,000-person tree must take under 50 ms for layout
and redraw. Measured numbers are in `docs/decisions.md`.

## Layout

```
src/gentree/
  __main__.py  app.py  controller.py     # start-up, the single change pipeline
  core/        # Qt-free: model, commands + undo, layout, schema, BSON codec, persistence
  ui/          # PySide6: main window, view, scene, node and edge items, theme
tests/core/    # model, layout, schema/codec, persistence (incl. kill test)
tests/ui/      # items, rendering, workflow (offscreen)
docs/decisions.md   # every ambiguity decision, per milestone
gentree.spec        # optional PyInstaller spec (see below)
```

Every change goes through one path: a `Command`, then `TreeModel.changed`, the layout
engine, the scene redraw and finally the autosave request.

## Packaging (optional, untested)

`gentree.spec` is a PyInstaller spec. PyInstaller is not a project dependency, and this
spec has not been built or tested yet. To try it:

```sh
pip install pyinstaller
pyinstaller gentree.spec           # output in dist/Gentree (or dist/Gentree.app on macOS)
```
