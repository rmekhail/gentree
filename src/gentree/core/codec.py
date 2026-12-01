"""Byte-level codecs for ``.gtree`` files: the ``Codec`` protocol and ``BsonCodec``.

A codec only converts between bytes and a plain :data:`~gentree.core.schema.FileDict`;
all validation lives in :mod:`gentree.core.schema`. Splitting the two lets the
autosave service take a snapshot (:func:`~gentree.core.schema.dump_document`) on
the UI thread and encode it on a worker thread.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

import bson
from bson.codec_options import CodecOptions

from gentree.core.schema import (
    FileDict,
    InvalidTreeFile,
    TreeDocument,
    TreeEncodeError,
    dump_document,
    load_document,
)

__all__ = [
    "FILE_EXTENSION",
    "BsonCodec",
    "Codec",
    "decode_document",
    "encode_document",
]

FILE_EXTENSION = ".gtree"


class Codec(Protocol):
    """Converts a file snapshot to bytes and back."""

    def encode(self, snapshot: Mapping[str, Any]) -> bytes:
        """Encode a snapshot. Raises :class:`TreeEncodeError` if it cannot be encoded."""
        ...

    def decode(self, data: bytes) -> FileDict:
        """Decode bytes. Raises :class:`InvalidTreeFile` for corrupt or truncated data."""
        ...


class BsonCodec:
    """BSON codec (one top-level document per file)."""

    _OPTIONS: CodecOptions[dict[str, Any]] = CodecOptions(
        document_class=dict, tz_aware=True, unicode_decode_error_handler="strict"
    )

    def encode(self, snapshot: Mapping[str, Any]) -> bytes:
        try:
            data: bytes = bson.encode(snapshot, codec_options=self._OPTIONS)
        except UnicodeEncodeError as exc:
            raise TreeEncodeError(
                "The tree contains text that cannot be saved (invalid Unicode)."
            ) from exc
        except Exception as exc:
            raise TreeEncodeError(f"The tree could not be encoded: {exc}") from exc
        return data

    def decode(self, data: bytes) -> FileDict:
        if len(data) == 0:
            raise InvalidTreeFile("The file is empty.")
        try:
            doc = bson.decode(bytes(data), codec_options=self._OPTIONS)
        except Exception:
            # InvalidBSON, bad UTF-8, truncation, absurd nesting, ...: never partially load.
            raise InvalidTreeFile(
                "The file is damaged or is not a Gentree file (it could not be read)."
            ) from None
        if not isinstance(doc, dict):  # pragma: no cover - document_class=dict
            raise InvalidTreeFile("This is not a Gentree file (no top-level document).")
        return doc


def encode_document(doc: TreeDocument, codec: Codec | None = None) -> bytes:
    """Snapshot and encode ``doc`` (convenience for synchronous callers)."""
    return (codec or BsonCodec()).encode(dump_document(doc))


def decode_document(data: bytes, codec: Codec | None = None) -> TreeDocument:
    """Decode and validate file bytes. Raises :class:`InvalidTreeFile` on any problem."""
    return load_document((codec or BsonCodec()).decode(data))
