"""The INTERFACES.md payload schemas as pydantic models.

Section numbers in the docstrings point at INTERFACES.md. SidecarMetadata lives in
``sidecar.py`` because §6 defers its field semantics to METADATA_SCHEMA.md §1.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from pdfepub2md.schemas.base import Contract, Rfc3339
from pdfepub2md.schemas.defs import (
    FileState,
    JobState,
    PageStatus,
    ReasonCode,
    Route,
    RouteChoice,
    Sha256,
    SourceFormat,
)

Unit = Annotated[float, Field(ge=0.0, le=1.0)]
HeadingLevel = Annotated[int, Field(ge=1, le=6)]


# ---------------------------------------------------------------- §1 JobManifest


class JobFlags(Contract):
    """The four per-job controls. All four round-trip through the CLI and the UI."""

    allow_vision: bool = True
    strict: bool = False
    double_pass: bool = False
    sidecar: Literal["always", "auto"] = "auto"


class FileRecord(Contract):
    """§2. One per file in a bundle. ``reason`` is set on FAILED and REJECTED."""

    file_sha256: Sha256
    original_filename: str = Field(min_length=1, max_length=512)
    size_bytes: int = Field(ge=1)
    format: SourceFormat
    state: FileState
    reason: ReasonCode | None = None
    password_supplied: bool = False
    output_filename: str | None = None
    started_at: Rfc3339 | None = None
    completed_at: Rfc3339 | None = None


class JobManifest(Contract):
    """§1. Produced by the Upload API; the orchestrator is its sole writer thereafter."""

    job_id: UUID
    created_at: Rfc3339
    state: JobState
    flags: JobFlags
    files: list[FileRecord] = Field(min_length=1, max_length=50)


# ------------------------------------------------- §3 PageSignals / RouteDecision


class PageSignals(Contract):
    """§3. The four signals PageRoute decides on, computed by PdfInventory."""

    chars: int = Field(ge=0)
    replacement_ratio: Unit
    lexicon_hit_rate: Unit
    image_coverage: Unit


class RouteDecision(Contract):
    """§3. ``rule_fired`` records which of the five PIPELINE.md §3 rules selected the route.

    Recording it is what makes the TEST_STRATEGY.md §4 sweep replayable offline:
    the sidecar carries every input to the decision plus the decision taken.
    """

    page: int = Field(ge=1)
    route: RouteChoice
    signals: PageSignals
    rule_fired: int = Field(ge=1, le=5)


# ------------------------------------------------------------ §4 ExtractionResult


class PageUnit(Contract):
    """Unit of work for a PDF: one physical page."""

    page: int = Field(ge=1)


class ItemUnit(Contract):
    """Unit of work for an EPUB: one spine item."""

    item_id: str
    href: str


class FabricationSignals(Contract):
    """PIPELINE.md §6. Computed on the vision route only; the basis of decision D3.

    ``length_ratio`` is null when the OCR word count is zero — the ratio is undefined
    there, and recording null keeps the "no invented figures" rule intact rather than
    substituting a sentinel that later maths would treat as real.
    """

    ocr_vision_agreement: Unit
    length_ratio: Annotated[float, Field(ge=0)] | None
    illegible_marks: int = Field(ge=0)


class HeadingEvent(Contract):
    """A heading detected by an extractor, before Assemble normalises the hierarchy."""

    level: HeadingLevel
    text: str


class ExtractionResult(Contract):
    """§4. One per page (PDF) or spine item (EPUB).

    ``markdown_fragment`` MUST already conform to the OUTPUT_CONTRACT.md rules for its
    content, and MUST NOT carry the unit anchor: §4 gives anchor formatting a single
    owner in Assemble. :func:`pdfepub2md.contract.validator.check_fragment` enforces this.
    """

    unit: PageUnit | ItemUnit
    route: Route
    status: PageStatus
    markdown_fragment: str
    ocr_confidence: Annotated[float, Field(ge=0, le=100)] | None = None
    ocr_low_frac: Unit | None = None
    fabrication: FabricationSignals | None = None
    failure_reason: ReasonCode | None = None
    heading_events: list[HeadingEvent] | None = None

    @model_validator(mode="after")
    def _conditional_requirements(self) -> ExtractionResult:
        """The two ``allOf`` conditionals of §4."""
        if self.route is Route.VISION:
            if self.fabrication is None:
                raise ValueError("route 'vision' requires 'fabrication'")
            if self.ocr_confidence is None:
                raise ValueError("route 'vision' requires 'ocr_confidence'")
        if self.status is PageStatus.FAILED and self.failure_reason is None:
            raise ValueError("status 'failed' requires 'failure_reason'")
        return self


# --------------------------------------------------------- §5 AssembledDocument


class FrontMatter(Contract):
    """§5 and OUTPUT_CONTRACT.md §11. Minimal by design: it is loaded into context
    with the document, so anything beyond identification belongs in the sidecar."""

    title: str
    source: str
    sha256: Sha256
    pages: int | None = Field(default=None, ge=0)
    generator: str


class StructuralEntry(Contract):
    """A heading with the nearest preceding anchor, for the sidecar's structural map."""

    level: HeadingLevel
    text: str
    anchor: str


class AssembledDocument(Contract):
    """§5. The full Markdown plus the structural map, before Emit writes it out."""

    markdown: str
    front_matter: FrontMatter
    structural_map: list[StructuralEntry]


# ------------------------------------------------------------------ §8 FileTask


class FileTask(Contract):
    """§8. Queue message, at-least-once delivery assumed.

    ``attempt`` caps at 2 because ARCHITECTURE.md §9 returns a lost file to QUEUED at
    most once; a second lapse is FAILED ``worker_lost``, not a third attempt.
    """

    job_id: UUID
    file_sha256: Sha256
    attempt: int = Field(ge=1, le=2)


class StateReport(Contract):
    """§8. Worker → orchestrator body for ``POST /internal/files/{sha}/state``."""

    job_id: UUID
    state: FileState
    reason: ReasonCode | None = None
