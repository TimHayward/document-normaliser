"""Shared definitions from the INTERFACES.md ``$defs`` block.

Every enum here is transcribed verbatim from that block. Member order matches the
document so a reader can diff the two by eye.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated

from pydantic import Field

SHA256_PATTERN = r"^[0-9a-f]{64}$"
SHA256_RE = re.compile(SHA256_PATTERN)

Sha256 = Annotated[str, Field(pattern=SHA256_PATTERN)]


class JobState(StrEnum):
    CREATED = "CREATED"
    VALIDATING = "VALIDATING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    COMPLETED_WITH_ERRORS = "COMPLETED_WITH_ERRORS"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class FileState(StrEnum):
    QUEUED = "QUEUED"
    PROCESSING = "PROCESSING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    REJECTED = "REJECTED"


class PageStatus(StrEnum):
    OK = "ok"
    LOW_CONFIDENCE = "low_confidence"
    SUSPECT = "suspect"
    FAILED = "failed"


class Route(StrEnum):
    TEXT_LAYER = "text_layer"
    OCR = "ocr"
    VISION = "vision"


class RouteChoice(StrEnum):
    """The routes PageRoute may select.

    Narrower than :class:`Route` by design. ``RouteDecision.route`` in
    INTERFACES.md §3 admits only ``text_layer`` and ``ocr``: the vision route is
    reachable *only* by escalation out of the OCR stage (PIPELINE.md §5), never by
    routing. RISKS.md R4 leans on that as a structural cap on vision cost, so the
    narrowing is a safety property rather than an accident of transcription.
    """

    TEXT_LAYER = "text_layer"
    OCR = "ocr"


class ReasonCode(StrEnum):
    LIMIT_EXCEEDED = "limit_exceeded"
    TYPE_SNIFF_FAILED = "type_sniff_failed"
    DRM_PROTECTED = "drm_protected"
    ENCRYPTED_NO_PASSWORD = "encrypted_no_password"
    PDF_PARSE_ERROR = "pdf_parse_error"
    EPUB_PARSE_ERROR = "epub_parse_error"
    TEXT_EXTRACT_ERROR = "text_extract_error"
    VISION_FAILED = "vision_failed"
    VISION_REFUSED = "vision_refused"
    VISION_DISABLED = "vision_disabled"
    ASSEMBLE_ERROR = "assemble_error"
    WORKER_LOST = "worker_lost"
    ARCHIVE_BOMB = "archive_bomb"


class SourceFormat(StrEnum):
    """``FileRecord.format`` (INTERFACES.md §2). ``unknown`` survives a failed sniff."""

    PDF = "pdf"
    EPUB = "epub"
    UNKNOWN = "unknown"


#: Status ordering used by the TEST_STRATEGY.md §3 regression rule "no page's status
#: may worsen". Lower index is better.
STATUS_ORDER: tuple[PageStatus, ...] = (
    PageStatus.OK,
    PageStatus.LOW_CONFIDENCE,
    PageStatus.SUSPECT,
    PageStatus.FAILED,
)


def status_rank(status: PageStatus) -> int:
    """Position of *status* in :data:`STATUS_ORDER`; higher is worse."""
    return STATUS_ORDER.index(status)


def downgrade(status: PageStatus) -> PageStatus:
    """One step down the ordering, saturating at ``suspect``.

    PIPELINE.md §6 downgrades ``ok`` → ``low_confidence`` → ``suspect`` when
    ``length_ratio`` falls outside [0.5, 2.0]. That rule never reaches ``failed``:
    failure is assigned by the explicit conditions in §6, not by downgrade.
    """
    if status is PageStatus.SUSPECT or status is PageStatus.FAILED:
        return status
    return STATUS_ORDER[status_rank(status) + 1]
