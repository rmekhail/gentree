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
import json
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
    "LOCK_SUFFIX",
    "RECENT_LIMIT",
    "TMP_SUFFIX",
    "AutosaveService",
    "Preferences",
    "RecentFiles",
    "SaveEvent",
    "SaveState",
    "atomic_write",
    "backup_path",
    "ensure_directory",
    "lock_path_for",
    "read_document",
    "remove_file",
    "same_file",
    "tmp_path_for",
]

log = logging.getLogger(__name__)

TMP_SUFFIX: Final = ".tmp"
BACKUP_SUFFIX: Final = ".bak"
LOCK_SUFFIX: Final = ".lock"
RECENT_LIMIT: Final = 10
DEFAULT_RETRIES: Final = 3  # retries after the first attempt
DEFAULT_BACKOFF_S: Final = 0.2  # first retry delay; doubles each retry
FLUSH_TIMEOUT_S: Final = 5.0


def tmp_path_for(path: Path) -> Path:
    return path.with_name(path.name + TMP_SUFFIX)


def backup_path(path: Path) -> Path:
    return path.with_name(path.name + BACKUP_SUFFIX)


def lock_path_for(path: Path) -> Path:
    """The lock file guarding ``path`` against a second writer: ``<file>.lock``."""
    return path.with_name(path.name + LOCK_SUFFIX)


def ensure_directory(directory: Path) -> None:
    """Create ``directory`` (and parents) if missing. Raises ``OSError``."""
    directory.mkdir(parents=True, exist_ok=True)


def same_file(a: Path, b: Path) -> bool:
    """True if ``a`` and ``b`` name the same file (also on case-insensitive file
    systems and through symlinks); falls back to comparing resolved paths."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return Path(a).resolve() == Path(b).resolve()


def remove_file(path: Path) -> bool:
    """Delete ``path`` if it exists. Returns False (and logs) if it could not be removed."""
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("could not remove %s: %s", path, exc)
        return False
    return True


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


class RecentFiles:
    """Most-recently-used document paths, newest first, stored as JSON in ``store``.

    Paths are made absolute, duplicates are moved to the front and the list is
    capped at ``limit``. With ``store=None`` the list lives in memory only. A
    missing or unreadable store starts empty; write errors are logged, never
    raised (the list is a convenience).
    """

    def __init__(self, store: Path | None, limit: int = RECENT_LIMIT) -> None:
        self._store = store
        self._limit = limit
        self._paths: list[Path] = self._load()

    @property
    def store(self) -> Path | None:
        return self._store

    def paths(self) -> list[Path]:
        return list(self._paths)

    def add(self, path: Path) -> None:
        p = self._normalize(path)
        self._paths = [p, *(q for q in self._paths if q != p)][: self._limit]
        self._save()

    def remove(self, path: Path) -> None:
        p = self._normalize(path)
        if p in self._paths:
            self._paths = [q for q in self._paths if q != p]
            self._save()

    def prune(self) -> list[Path]:
        """Drop entries whose file no longer exists; return the remaining paths."""
        kept = [p for p in self._paths if p.is_file()]
        if kept != self._paths:
            self._paths = kept
            self._save()
        return list(kept)

    def clear(self) -> None:
        self._paths = []
        self._save()

    @staticmethod
    def _normalize(path: Path) -> Path:
        return Path(os.path.abspath(Path(path).expanduser()))

    def _load(self) -> list[Path]:
        if self._store is None or not self._store.exists():
            return []
        try:
            raw = json.loads(self._store.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log.warning("ignoring unreadable recent files list %s: %s", self._store, exc)
            return []
        if not isinstance(raw, list):
            return []
        paths: list[Path] = []
        for entry in raw:
            if isinstance(entry, str) and entry:
                p = self._normalize(Path(entry))
                if p not in paths:
                    paths.append(p)
        return paths[: self._limit]

    def _save(self) -> None:
        if self._store is None:
            return
        data = json.dumps([str(p) for p in self._paths], ensure_ascii=False, indent=1)
        try:
            atomic_write(self._store, data.encode("utf-8"))
        except OSError as exc:
            log.warning("could not save recent files list %s: %s", self._store, exc)


class Preferences:
    """Small user preferences stored as a JSON object in ``store`` (None: memory only).

    Unknown keys are kept; a missing or unreadable store gives the defaults;
    write errors are logged, never raised.
    """

    ANIMATIONS = "animations"
    DEFAULTS: Final[dict[str, bool]] = {ANIMATIONS: True}

    def __init__(self, store: Path | None) -> None:
        self._store = store
        self._values: dict[str, object] = self._load()

    @property
    def store(self) -> Path | None:
        return self._store

    @property
    def animations(self) -> bool:
        value = self._values.get(self.ANIMATIONS, self.DEFAULTS[self.ANIMATIONS])
        return value if isinstance(value, bool) else self.DEFAULTS[self.ANIMATIONS]

    @animations.setter
    def animations(self, enabled: bool) -> None:
        if self._values.get(self.ANIMATIONS) == enabled:
            return
        self._values[self.ANIMATIONS] = bool(enabled)
        self._save()

    def _load(self) -> dict[str, object]:
        if self._store is None or not self._store.exists():
            return {}
        try:
            raw = json.loads(self._store.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log.warning("ignoring unreadable preferences %s: %s", self._store, exc)
            return {}
        return dict(raw) if isinstance(raw, dict) else {}

    def _save(self) -> None:
        if self._store is None:
            return
        data = json.dumps(self._values, ensure_ascii=False, indent=1, sort_keys=True)
        try:
            atomic_write(self._store, data.encode("utf-8"))
        except OSError as exc:
            log.warning("could not save preferences %s: %s", self._store, exc)
