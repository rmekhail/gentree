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
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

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


@pytest.fixture(autouse=True)
def _usable_qt_event_loop() -> None:
    """Undo a stale application quit left behind by an earlier test (see module doc)."""
    if "PySide6.QtWidgets" not in sys.modules:
        return
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        return
    probe = QEventLoop()
    QTimer.singleShot(0, lambda: probe.exit(0))
    if probe.exec() == 0:
        return
    # QCoreApplication.exec() clears the stale quit flag on entry and on exit.
    QTimer.singleShot(0, app.quit)
    app.exec()
