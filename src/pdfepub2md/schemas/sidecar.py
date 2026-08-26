"""SidecarMetadata — the machine form of METADATA_SCHEMA.md §1.

INTERFACES.md §6 defers this schema's field semantics wholly to METADATA_SCHEMA.md and
requires it to be generated from those tables verbatim, with ``additionalProperties:
false`` at every level and five conditional requirements. Each conditional is
implemented once, in :meth:`SidecarMetadata._conditional_requirements`, and named there
against the table row it comes from.

METADATA_SCHEMA.md §2: the sidecar never contains extracted text. It is provenance and
quality only, so it can be retained on a different schedule from the content itself.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from pdfepub2md.schemas.base import Contract, Rfc3339
from pdfepub2md.schemas.defs import PageStatus, ReasonCode, Route, Sha256
from pdfepub2md.schemas.models import (
    FabricationSignals,
    PageSignals,
    StructuralEntry,
)

SCHEMA_VERSION = "1.0.0"

TokenCountMethod = Literal["anthropic_count_tokens", "bytes/4"]


class ToolVersions(Contract):
    """"Exact versions used; keys absent for tools not invoked" — hence only
    ``application`` is required: it is the one tool always invoked."""

    application: str
    pymupdf: str | None = None
    tesseract: str | None = None
    bs4: str | None = None


class ModelVersions(Contract):
    """Required whenever the vision route was used. ``prompt_version`` pins the fixed,
    versioned prompt protocol of PIPELINE.md §6 so a transcription can be re-read
    against the instructions that produced it."""

    vision_model: str
    prompt_version: str


class PageEntry(Contract):
    """One physical PDF page. ``route`` is the *final* route: ``vision`` implies the
    page began as ``ocr`` and escalated."""

    page: int = Field(ge=1)
    route: Route
    status: PageStatus
    signals: PageSignals
    ocr_confidence: Annotated[float, Field(ge=0, le=100)] | None = None
    ocr_low_frac: Annotated[float, Field(ge=0, le=1)] | None = None
    fabrication: FabricationSignals | None = None
    failure_reason: ReasonCode | None = None

    @model_validator(mode="after")
    def _conditional_requirements(self) -> PageEntry:
        if self.route is not Route.TEXT_LAYER and self.ocr_confidence is None:
            raise ValueError(f"route {self.route.value!r} requires 'ocr_confidence'")
        if self.route is Route.VISION and self.fabrication is None:
            raise ValueError("route 'vision' requires 'fabrication'")
        if self.status is PageStatus.FAILED and self.failure_reason is None:
            raise ValueError("status 'failed' requires 'failure_reason'")
        return self


class ItemEntry(Contract):
    """One EPUB spine item. No confidence machinery: EPUB text is authoritative
    (PIPELINE.md §7), so the only statuses are ``ok`` and ``failed``."""

    item_id: str
    href: str
    status: Literal[PageStatus.OK, PageStatus.FAILED]
    failure_reason: ReasonCode | None = None


class SidecarMetadata(Contract):
    """The complete sidecar. Written per PIPELINE.md §10: on ``sidecar: always``, or
    automatically whenever any page is not ``ok`` or any page failed."""

    schema_version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    source_filename: str
    source_sha256: Sha256
    format: Literal["pdf", "epub"]
    output_filename: str
    page_count: int | None = Field(default=None, ge=0)
    spine_item_count: int | None = Field(default=None, ge=0)
    job_id: UUID
    started_at: Rfc3339
    completed_at: Rfc3339
    tool_versions: ToolVersions
    model_versions: ModelVersions | None = None
    token_count: int = Field(ge=0)
    token_count_method: TokenCountMethod
    structural_map: list[StructuralEntry]
    pages: list[PageEntry] | None = None
    items: list[ItemEntry] | None = None
    warnings: list[str] | None = None

    @model_validator(mode="after")
    def _conditional_requirements(self) -> SidecarMetadata:
        """The five conditionals INTERFACES.md §6 enumerates.

        Each is stated as an *iff*: the pdf fields must be absent on an epub sidecar and
        vice versa. A permissive reading would let an epub sidecar carry a stray
        ``page_count``, which METADATA_SCHEMA.md's "absent for epub" forbids.
        """
        if self.format == "pdf":
            if self.page_count is None:
                raise ValueError("format 'pdf' requires 'page_count'")
            if self.pages is None:
                raise ValueError("format 'pdf' requires 'pages'")
            if self.spine_item_count is not None or self.items is not None:
                raise ValueError("format 'pdf' forbids 'spine_item_count' and 'items'")
        else:
            if self.spine_item_count is None:
                raise ValueError("format 'epub' requires 'spine_item_count'")
            if self.items is None:
                raise ValueError("format 'epub' requires 'items'")
            if self.page_count is not None or self.pages is not None:
                raise ValueError("format 'epub' forbids 'page_count' and 'pages'")

        used_vision = any(page.route is Route.VISION for page in self.pages or ())
        if used_vision and self.model_versions is None:
            raise ValueError("a page routed 'vision' requires 'model_versions'")
        return self
