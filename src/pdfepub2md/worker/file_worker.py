"""The file worker (ARCHITECTURE.md §3, WP04).

Claims a task, runs the pipeline for one file, and reports the outcome through the
orchestrator. §3: "A worker crash affects only its file."

The worker never writes manifest state. §9 makes the orchestrator the sole writer, and the
worker reaches it through :meth:`~pdfepub2md.orchestrator.Orchestrator.report` — the same
call the HTTP endpoint of INTERFACES.md §8 makes, so an in-process worker and a remote one
travel identical paths.

Every refusal and failure the conversion can raise is mapped to a
:class:`~pdfepub2md.schemas.ReasonCode` here. An unmapped exception would leave a file stuck
in PROCESSING until its lease lapsed, and §9 would then report it as ``worker_lost`` — which
would be a lie about a file that failed for an entirely knowable reason.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from pdfepub2md.convert import UnsupportedRoute, convert_file
from pdfepub2md.epub import ArchiveBomb, DrmProtected, EpubParseError
from pdfepub2md.extract.ocr import OcrEngine
from pdfepub2md.extract.vision import VisionClient
from pdfepub2md.orchestrator import Orchestrator
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.pdf.reader import Encrypted, ParseError, PdfReader
from pdfepub2md.queue.base import TaskQueue
from pdfepub2md.schemas import FileState, JobManifest, ReasonCode
from pdfepub2md.store.layout import Storage

logger = logging.getLogger(__name__)

#: Every failure the conversion can raise, and the reason code it means. Ordered
#: most-specific-first because ``EpubParseError`` and friends share a base.
_REASONS: tuple[tuple[type[Exception], ReasonCode], ...] = (
    (DrmProtected, ReasonCode.DRM_PROTECTED),
    (ArchiveBomb, ReasonCode.ARCHIVE_BOMB),
    (EpubParseError, ReasonCode.EPUB_PARSE_ERROR),
    (Encrypted, ReasonCode.ENCRYPTED_NO_PASSWORD),
    (ParseError, ReasonCode.PDF_PARSE_ERROR),
)


@dataclass
class FileWorker:
    """Drains tasks from the queue, one file at a time."""

    storage: Storage
    orchestrator: Orchestrator
    queue: TaskQueue
    reader: PdfReader | None = None
    ocr_engine: OcrEngine | None = None
    vision_client: VisionClient | None = None

    def __post_init__(self) -> None:
        if self.reader is None:
            self.reader = PyMuPdfReader()

    def run_once(self) -> bool:
        """Claim and process one task. Returns False when the queue is empty."""
        lease = self.queue.claim()
        if lease is None:
            return False

        task = lease.task
        try:
            manifest = self.orchestrator.status(task.job_id)
        except KeyError:
            # The job is gone. Acknowledge so the task does not circulate forever.
            self.queue.acknowledge(lease.lease_id)
            return True

        record = next(
            (item for item in manifest.files if item.file_sha256 == task.file_sha256), None
        )
        if record is None or record.state is not FileState.QUEUED:
            # Already handled, or not ours. At-least-once delivery makes this normal.
            self.queue.acknowledge(lease.lease_id)
            return True

        self.orchestrator.report(task.job_id, task.file_sha256, FileState.PROCESSING)
        self._process(manifest, task.file_sha256, record.original_filename)
        self.queue.acknowledge(lease.lease_id)
        return True

    def drain(self, limit: int | None = None) -> int:
        """Process until the queue empties, or until *limit* tasks have been handled."""
        handled = 0
        while limit is None or handled < limit:
            if not self.run_once():
                break
            handled += 1
        return handled

    def _process(self, manifest: JobManifest, file_sha256: str, filename: str) -> None:
        """Convert one file and report its outcome. Never raises past this point.

        §3: "A worker crash affects only its file." An exception escaping here would take
        the whole worker down, and with it every other file it was going to handle.
        """
        source = self.storage.blob(file_sha256)
        try:
            result = convert_file(
                self.reader,  # type: ignore[arg-type]
                self.storage,
                source,
                flags=manifest.flags,
                ocr_engine=self.ocr_engine,
                vision_client=self.vision_client,
                original_name=filename,
            )
        except UnsupportedRoute as error:
            # No OCR engine for a scanned file. Deployment-level, not the file's fault, but
            # the file still cannot be converted — and saying so beats leaving it hanging.
            logger.warning("%s: %s", filename, error)
            self._fail(manifest, file_sha256, ReasonCode.TEXT_EXTRACT_ERROR)
            return
        except Exception as error:  # noqa: BLE001 - mapped below, never propagated
            self._fail(manifest, file_sha256, _reason_for(error))
            logger.warning("%s failed: %s: %s", filename, type(error).__name__, error)
            return

        self.orchestrator.report(
            manifest.job_id,
            file_sha256,
            FileState.SUCCEEDED,
            output_filename=result.output_path.name,
        )

    def _fail(self, manifest: JobManifest, file_sha256: str, reason: ReasonCode) -> None:
        self.orchestrator.report(manifest.job_id, file_sha256, FileState.FAILED, reason)


def _reason_for(error: Exception) -> ReasonCode:
    """Map an exception to its reason code.

    The fallback is ``assemble_error`` rather than a generic one: by the time an unmapped
    exception escapes the conversion, every earlier stage has its own reason, so what is
    left is a defect in assembly or emission. PIPELINE.md §8 names that code for exactly
    the "any exception" case.
    """
    for kind, reason in _REASONS:
        if isinstance(error, kind):
            return reason
    return ReasonCode.ASSEMBLE_ERROR


def build_worker(
    data_dir: Path,
    ocr_engine: OcrEngine | None = None,
    vision_client: VisionClient | None = None,
) -> FileWorker:
    """A worker wired to the same storage and queue the API uses."""
    from pdfepub2md.orchestrator import JobStore
    from pdfepub2md.queue import SqliteQueue

    storage = Storage(data_dir).ensure()
    store = JobStore(storage)
    queue = SqliteQueue(data_dir / "queue.db")
    return FileWorker(
        storage=storage,
        orchestrator=Orchestrator(store, queue),
        queue=queue,
        ocr_engine=ocr_engine,
        vision_client=vision_client,
    )
