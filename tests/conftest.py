"""Shared pytest configuration.

UI tests run headless: force the offscreen Qt platform before any Qt import.

Every test fails if the controller logs ``pipeline stage failed`` (a swallowed
layout/sync/save error), unless it is marked ``pipeline_errors_expected``
because it injects such an error on purpose.

Before each test, the Qt event loop is checked and repaired if an earlier test
left the application "quitting" (a late ``QCoreApplication.exit`` after
``exec()`` returned makes every later ``QEventLoop.exec`` return at once, so
``qtbot.wait``/timers would silently stop working).
"""

import json
import logging
import os
import shutil
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


_DATA_DIR_KEY = pytest.StashKey[str]()


def pytest_configure(config: pytest.Config) -> None:
    """Keep the app-data location (untitled autosave) away from real user data.

    ``GENTREE_DATA_DIR`` points at a throwaway directory for this process and every
    subprocess that inherits the environment; QStandardPaths test mode is a second
    safety net for in-process code that asks Qt directly.
    """
    from PySide6.QtCore import QStandardPaths

    data_dir = tempfile.mkdtemp(prefix="gentree-test-data-")
    os.environ["GENTREE_DATA_DIR"] = data_dir
    config.stash[_DATA_DIR_KEY] = data_dir
    QStandardPaths.setTestModeEnabled(True)


def pytest_unconfigure(config: pytest.Config) -> None:
    """Remove this session's throwaway app-data directory."""
    data_dir = config.stash.get(_DATA_DIR_KEY, None)
    if data_dir is not None:
        shutil.rmtree(data_dir, ignore_errors=True)


FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def unicode_names() -> dict[str, str]:
    """Named Unicode test strings (RTL, CJK, combining marks, ZWJ emoji, newlines...)."""
    with (FIXTURES_DIR / "unicode_names.json").open(encoding="utf-8") as f:
        data: dict[str, str] = json.load(f)
    return data


PIPELINE_FAILURE_MESSAGE = "pipeline stage failed"


class _RecordingHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


@pytest.fixture(autouse=True)
def _fail_on_pipeline_errors(request: pytest.FixtureRequest) -> Iterator[None]:
    """Fail the test if the controller swallowed a pipeline stage error."""
    handler = _RecordingHandler()
    logger = logging.getLogger("gentree.controller")
    logger.addHandler(handler)
    try:
        yield
    finally:
        logger.removeHandler(handler)
    if request.node.get_closest_marker("pipeline_errors_expected") is not None:
        return
    failures = [m for m in handler.messages if PIPELINE_FAILURE_MESSAGE in m]
    if failures:
        pytest.fail(
            f"controller logged {len(failures)} unexpected '{PIPELINE_FAILURE_MESSAGE}' "
            "error(s); mark the test with @pytest.mark.pipeline_errors_expected if intended",
            pytrace=False,
        )


def _qt_event_loop_is_stale() -> bool:
    """True if a stale application quit makes ``QEventLoop.exec`` return at once."""
    if "PySide6.QtWidgets" not in sys.modules:
        return False
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication

    if QApplication.instance() is None:
        return False
    probe = QEventLoop()
    QTimer.singleShot(0, lambda: probe.exit(0))
    return probe.exec() != 0


def _repair_qt_event_loop() -> None:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    assert app is not None
    # QCoreApplication.exec() clears the stale quit flag on entry and on exit.
    QTimer.singleShot(0, app.quit)
    app.exec()


@pytest.fixture(autouse=True)
def _usable_qt_event_loop(request: pytest.FixtureRequest) -> Iterator[None]:
    """Keep the Qt event loop usable and blame the test that broke it (see module doc).

    Before the test: repair a stale quit (defensive; should never trigger).
    After the test (and after pytest-qt's own teardown): if this test left the
    application quitting, repair it so later tests are unaffected and fail this
    test, so the cause is fixed instead of silently masked.
    """
    if _qt_event_loop_is_stale():
        _repair_qt_event_loop()
    yield
    if _qt_event_loop_is_stale():
        _repair_qt_event_loop()
        pytest.fail(
            f"{request.node.nodeid} left the Qt application in a stale 'quitting' state "
            "(a late QEvent.Quit was delivered outside exec()); later event loops would "
            "return immediately",
            pytrace=False,
        )
