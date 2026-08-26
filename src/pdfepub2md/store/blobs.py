"""Content-addressed blob storage with streaming SHA-256 (WP02).

PIPELINE.md §1: intake "streams to storage while hashing". The file is never read twice
and never held in memory whole — a 200 MB per-file limit (ARCHITECTURE.md §6) makes both
of those non-negotiable.

Content addressing is what makes resumability work: ARCHITECTURE.md §6 notes that a
re-uploaded identical file resumes at the assembler, because its page work is already
keyed by the same hash.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from pdfepub2md.store.atomic import replace_atomically
from pdfepub2md.store.layout import Storage

CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True, slots=True)
class BlobInfo:
    sha256: str
    size_bytes: int
    path: Path
    deduplicated: bool
    """True when an identical blob already existed, so nothing new was written."""


def write_blob(storage: Storage, source: BinaryIO) -> BlobInfo:
    """Stream *source* into the blob store, returning its hash and size.

    The bytes land in a temporary file first and are renamed into place only once the
    hash is known — the destination name *is* the hash, so it cannot be chosen earlier.
    A reader can therefore never observe a partially written blob under its final name.
    """
    storage.blobs.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0

    handle, temp_name = tempfile.mkstemp(dir=storage.blobs, prefix=".incoming-")
    temp_path = Path(temp_name)
    try:
        with os.fdopen(handle, "wb") as sink:
            while chunk := source.read(CHUNK_SIZE):
                digest.update(chunk)
                size += len(chunk)
                sink.write(chunk)

        sha256 = digest.hexdigest()
        destination = storage.blob(sha256)
        if destination.exists():
            temp_path.unlink()
            return BlobInfo(sha256, size, destination, deduplicated=True)

        replace_atomically(temp_path, destination)
        return BlobInfo(sha256, size, destination, deduplicated=False)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def write_blob_from_path(storage: Storage, path: Path) -> BlobInfo:
    """Convenience wrapper for the CLI, which starts from a file on disk."""
    with path.open("rb") as source:
        return write_blob(storage, source)
