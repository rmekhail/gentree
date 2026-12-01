"""Shared pytest configuration.

UI tests run headless: force the offscreen Qt platform before any Qt import.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
