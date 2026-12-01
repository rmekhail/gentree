"""Atomic file persistence and the background autosave service (no Qt).

* :func:`atomic_write` writes ``<file>.tmp``, fsyncs it, ``os.replace``s it over
  the target and fsyncs the directory (where the platform supports it), so the
  target is always either the old or the new complete file.
* :class:`AutosaveService` owns **one** worker thread. The UI thread hands it
  plain snapshots (:func:`gentree.core.schema.dump_document`) through
  :meth:`AutosaveService.request_save`; only the latest pending snapshot is
  kept (latest-wins coalescing). The worker encodes and writes it, retrying
  I/O errors 3 times with exponential backoff, and rotates ``<file>.bak`` (a
  copy of the pre-session file) once per session before the first overwrite.
  :meth:`AutosaveService.close` flushes with a timeout.

Status changes are reported through an ``on_status`` callback **on the worker
thread**; the UI layer is responsible for marshalling them to its own thread.
"""

from __future__ import annotations

import enum
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from gentree.core.codec import BsonCodec, Codec, decode_document
from gentree.core.schema import FileDict, TreeDocument

__all__ = [
    "BACKUP_SUFFIX",
    "DEFAULT_BACKOFF_S",
    "DEFAULT_RETRIES",
    "FLUSH_TIMEOUT_S",
    "TMP_SUFFIX",
    "AutosaveService",
    "SaveEvent",
    "SaveState",
    "atomic_write",
    "backup_path",
    "read_document",
    "tmp_path_for",
]

log = logging.getLogger(__name__)

TMP_SUFFIX: Final = ".tmp"
BACKUP_SUFFIX: Final = ".bak"
DEFAULT_RETRIES: Final = 3  # retries after the first attempt
DEFAULT_BACKOFF_S: Final = 0.2  # first retry delay; doubles each retry
FLUSH_TIMEOUT_S: Final = 5.0


def tmp_path_for(path: Path) -> Path:
    return path.with_name(path.name + TMP_SUFFIX)


def backup_path(path: Path) -> Path:
    return path.with_name(path.name + BACKUP_SUFFIX)


def _fsync_directory(directory: Path) -> None:
    """Make a rename durable. Not supported on Windows (silently skipped)."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(directory, flags)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass  # some file systems refuse fsync on directories
    finally:
        os.close(fd)


def atomic_write(path: Path, data: bytes) -> None:
    """Atomically replace ``path`` with ``data`` (``.tmp`` + fsync + ``os.replace``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tmp_path_for(path)
    with tmp.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _fsync_directory(path.parent)


def read_document(path: Path, codec: Codec | None = None) -> TreeDocument:
    """Load and validate a ``.gtree`` file. Raises ``OSError`` or ``InvalidTreeFile``."""
    return decode_document(path.read_bytes(), codec)


class SaveState(enum.StrEnum):
    SAVING = "saving"
    SAVED = "saved"
    FAILED = "failed"


@dataclass(frozen=True)
class SaveEvent:
    """One status change of the autosave service."""

    state: SaveState
    path: Path
    error: str | None = None


StatusCallback = Callable[[SaveEvent], None]


class AutosaveService:
    """Writes snapshots of one document file on a single background thread."""

    def __init__(
        self,
        path: Path,
        codec: Codec | None = None,
        *,
        retries: int = DEFAULT_RETRIES,
        backoff_s: float = DEFAULT_BACKOFF_S,
        on_status: StatusCallback | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._path = Path(path)
        self._codec: Codec = codec if codec is not None else BsonCodec()
        self._retries = retries
        self._backoff_s = backoff_s
        self._on_status = on_status
        self._sleep = sleep
        self._cond = threading.Condition()
        self._pending: FileDict | None = None
        self._busy = False
        self._closed = False
        self._backed_up = False
        self.saves_written = 0
        self.last_event: SaveEvent | None = None
        self._thread = threading.Thread(target=self._run, name="gentree-autosave", daemon=True)
        self._thread.start()

    # ------------------------------------------------------------- UI thread
    @property
    def path(self) -> Path:
        return self._path

    def request_save(self, snapshot: FileDict) -> None:
        """Queue ``snapshot`` for writing, replacing any snapshot not yet written."""
        with self._cond:
            if self._closed:
                log.warning("autosave request after close ignored")
                return
            self._pending = snapshot
            self._cond.notify_all()

    def report_failure(self, message: str) -> None:
        """Report a save that failed before reaching the worker (e.g. snapshot error)."""
        self._emit(SaveEvent(SaveState.FAILED, self._path, message))

    def is_idle(self) -> bool:
        with self._cond:
            return self._pending is None and not self._busy

    def flush(self, timeout: float = FLUSH_TIMEOUT_S) -> bool:
        """Wait until everything requested so far is written. False on timeout."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._pending is not None or self._busy:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._thread.is_alive():
                    return False
                self._cond.wait(remaining)
            return True

    def close(self, timeout: float = FLUSH_TIMEOUT_S) -> bool:
        """Flush pending work (at most ``timeout`` seconds) and stop the worker."""
        deadline = time.monotonic() + timeout
        with self._cond:
            self._closed = True
            self._cond.notify_all()
        self._thread.join(max(0.0, deadline - time.monotonic()))
        done = not self._thread.is_alive()
        if not done:
            log.error("autosave did not finish within %.1f s", timeout)
        return done

    # ---------------------------------------------------------------- worker
    def _run(self) -> None:
        while True:
            with self._cond:
                while self._pending is None and not self._closed:
                    self._cond.wait()
                if self._pending is None:
                    return  # closed and nothing left
                snapshot, self._pending = self._pending, None
                self._busy = True
            try:
                self._save(snapshot)
            except Exception as exc:  # never let the worker die
                log.exception("autosave crashed")
                self._emit(SaveEvent(SaveState.FAILED, self._path, str(exc)))
            finally:
                with self._cond:
                    self._busy = False
                    self._cond.notify_all()

    def _save(self, snapshot: FileDict) -> None:
        self._emit(SaveEvent(SaveState.SAVING, self._path))
        try:
            data = self._codec.encode(snapshot)
        except Exception as exc:  # deterministic: retrying cannot help
            self._emit(SaveEvent(SaveState.FAILED, self._path, str(exc)))
            return
        error: OSError | None = None
        for attempt in range(self._retries + 1):
            if attempt:
                self._sleep(self._backoff_s * 2 ** (attempt - 1))
                with self._cond:
                    if self._pending is not None:
                        return  # a newer snapshot supersedes this one
            try:
                self._rotate_backup_once()
                atomic_write(self._path, data)
            except OSError as exc:
                error = exc
                log.warning("autosave attempt %d failed: %s", attempt + 1, exc)
                continue
            self.saves_written += 1
            self._emit(SaveEvent(SaveState.SAVED, self._path))
            return
        self._emit(SaveEvent(SaveState.FAILED, self._path, str(error)))

    def _rotate_backup_once(self) -> None:
        """Before the session's first overwrite, copy the existing file to ``.bak``."""
        if self._backed_up:
            return
        if self._path.exists():
            atomic_write(backup_path(self._path), self._path.read_bytes())
        self._backed_up = True

    def _emit(self, event: SaveEvent) -> None:
        self.last_event = event
        if self._on_status is None:
            return
        try:
            self._on_status(event)
        except Exception:
            log.exception("autosave status callback failed")
