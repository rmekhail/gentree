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
