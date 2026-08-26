"""Intake — PIPELINE.md §1 and ARCHITECTURE.md §6 and §8 (WP03).

Streams each uploaded file to the blob store while hashing it, sniffs its type, applies the
limits, and produces a :class:`~pdfepub2md.schemas.FileRecord` per file.

**Per-file rejection never fails the bundle.** §1: "Violations set the FileRecord to
REJECTED with a reason code; the job proceeds." Someone uploading forty books and one
DRM-protected one should get thirty-nine conversions and a named refusal, not an error page.

**The name is not evidence.** §1 sniffs magic bytes because the filename is user-supplied.
F15 is a truncated file with a ``.pdf`` extension, and trusting the extension would send it
into the PDF parser to fail there instead of being refused cleanly at the door.

Hashing happens during the stream, never by re-reading: with a 200 MB per-file ceiling
(§6), buffering a file to hash it afterwards is how a server runs out of memory.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from pdfepub2md.schemas import (
    FileRecord,
    FileState,
    JobFlags,
    JobManifest,
    JobState,
    ReasonCode,
    SourceFormat,
)
from pdfepub2md.store.atomic import replace_atomically
from pdfepub2md.store.layout import Storage

#: ARCHITECTURE.md §6 upload limits (all ASSUMPTION, escalated as RISKS.md R6).
MAX_FILES_PER_BUNDLE = 50
MAX_FILE_BYTES = 200 * 1024 * 1024
MAX_BUNDLE_BYTES = 1024 * 1024 * 1024

#: §1's magic-byte tests.
PDF_MAGIC = b"%PDF-"
ZIP_MAGIC = b"PK\x03\x04"
EPUB_MIMETYPE = b"application/epub+zip"

CHUNK = 1024 * 1024


class BundleTooLarge(Exception):
    """The bundle as a whole exceeds §6's limits.

    Distinct from a per-file rejection: a file over its limit is refused individually and
    the job proceeds, but a bundle over *its* limit was never a valid request.
    """


@dataclass(frozen=True, slots=True)
class Upload:
    """One incoming file."""

    filename: str
    stream: BinaryIO
    password: str | None = None


@dataclass(frozen=True, slots=True)
class Intake:
    """Applies §1 to a bundle."""

    storage: Storage
    max_files: int = MAX_FILES_PER_BUNDLE
    max_file_bytes: int = MAX_FILE_BYTES
    max_bundle_bytes: int = MAX_BUNDLE_BYTES

    def accept(self, uploads: list[Upload], flags: JobFlags | None = None) -> JobManifest:
        """Build a manifest for the bundle, rejecting individual files as §8 requires."""
        if len(uploads) > self.max_files:
            raise BundleTooLarge(
                f"{len(uploads)} files exceeds the {self.max_files}-file bundle limit"
            )

        records: list[FileRecord] = []
        total = 0
        for upload in uploads:
            record, size = self._take(upload)
            total += size
            if total > self.max_bundle_bytes:
                raise BundleTooLarge(
                    f"bundle exceeds {self.max_bundle_bytes} bytes"
                )
            records.append(record)

        return JobManifest(
            job_id=uuid4(),
            created_at=datetime.now(UTC),
            state=JobState.CREATED,
            flags=flags or JobFlags(),
            files=records,
        )

    def _take(self, upload: Upload) -> tuple[FileRecord, int]:
        """Stream one file to storage, then classify it.

        The file lands on disk before it is judged, because the type sniff for EPUB needs to
        read a zip member — which cannot be done from a forward-only upload stream. It is
        written to a temporary path and only promoted to a content-addressed blob once it
        passes, so a refused file leaves nothing behind.
        """
        self.storage.blobs.mkdir(parents=True, exist_ok=True)
        handle, temp_name = tempfile.mkstemp(dir=self.storage.blobs, prefix=".upload-")
        temp_path = Path(temp_name)

        digest = hashlib.sha256()
        size = 0
        oversize = False
        try:
            with os.fdopen(handle, "wb") as sink:
                while chunk := upload.stream.read(CHUNK):
                    size += len(chunk)
                    if size > self.max_file_bytes:
                        # Stop reading rather than absorb an unbounded upload just to
                        # measure it. The refusal is already decided.
                        oversize = True
                        break
                    digest.update(chunk)
                    sink.write(chunk)

            if oversize:
                return self._refuse(upload, size, ReasonCode.LIMIT_EXCEEDED), size

            sha256 = digest.hexdigest()
            fmt, reason = sniff(temp_path)
            if reason is not None:
                return (
                    self._refuse(upload, size, reason, sha256=sha256, fmt=fmt),
                    size,
                )

            destination = self.storage.blob(sha256)
            if destination.exists():
                temp_path.unlink(missing_ok=True)
            else:
                replace_atomically(temp_path, destination)
                temp_path = destination  # so the finally-clause does not delete it

            return (
                FileRecord(
                    file_sha256=sha256,
                    original_filename=upload.filename,
                    size_bytes=size,
                    format=fmt,
                    state=FileState.QUEUED,
                    password_supplied=bool(upload.password),
                ),
                size,
            )
        finally:
            if temp_path.exists() and temp_path.parent == self.storage.blobs:
                if temp_path.name.startswith(".upload-"):
                    temp_path.unlink(missing_ok=True)

    def _refuse(
        self,
        upload: Upload,
        size: int,
        reason: ReasonCode,
        sha256: str | None = None,
        fmt: SourceFormat = SourceFormat.UNKNOWN,
    ) -> FileRecord:
        """A refused file still gets a record.

        §6: "A FAILED or REJECTED file still yields a file entry in the job result listing
        its reason code." Dropping it would leave the user comparing counts to work out
        which of their files vanished.
        """
        return FileRecord(
            file_sha256=sha256 or hashlib.sha256(upload.filename.encode()).hexdigest(),
            original_filename=upload.filename,
            size_bytes=max(size, 1),
            format=fmt,
            state=FileState.REJECTED,
            reason=reason,
            password_supplied=bool(upload.password),
        )


def sniff(path: Path) -> tuple[SourceFormat, ReasonCode | None]:
    """Classify a file by content (PIPELINE.md §1).

    Returns the format and, when the file must be refused, the reason. A DRM-protected EPUB
    sniffs as an EPUB and is refused with ``drm_protected`` rather than
    ``type_sniff_failed`` — F13 requires the specific reason, and "we could not tell what
    this is" would be both wrong and unhelpful.
    """
    with path.open("rb") as handle:
        header = handle.read(8)

    if header.startswith(PDF_MAGIC):
        return SourceFormat.PDF, None

    if not header.startswith(ZIP_MAGIC):
        return SourceFormat.UNKNOWN, ReasonCode.TYPE_SNIFF_FAILED

    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            if "mimetype" not in names:
                return SourceFormat.UNKNOWN, ReasonCode.TYPE_SNIFF_FAILED
            if archive.read("mimetype").strip() != EPUB_MIMETYPE:
                return SourceFormat.UNKNOWN, ReasonCode.TYPE_SNIFF_FAILED
            if _is_bomb(archive):
                return SourceFormat.EPUB, ReasonCode.ARCHIVE_BOMB
            if "META-INF/encryption.xml" in names:
                return SourceFormat.EPUB, ReasonCode.DRM_PROTECTED
    except (zipfile.BadZipFile, OSError):
        return SourceFormat.UNKNOWN, ReasonCode.TYPE_SNIFF_FAILED

    return SourceFormat.EPUB, None


def _is_bomb(archive: zipfile.ZipFile) -> bool:
    """ARCHITECTURE.md §8's archive-bomb bounds, checked on the declared sizes.

    Declared, not actual: the point is to refuse *before* expanding anything, and the zip
    directory states both figures without reading a byte of content.
    """
    from pdfepub2md.epub.container import MAX_COMPRESSION_RATIO, MAX_MEMBER_BYTES

    for info in archive.infolist():
        if info.file_size > MAX_MEMBER_BYTES:
            return True
        if info.compress_size > 0 and info.file_size / info.compress_size > MAX_COMPRESSION_RATIO:
            return True
    return False
