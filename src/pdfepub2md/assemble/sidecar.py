"""SidecarWrite — PIPELINE.md §10, decision D4.

The sidecar is provenance and quality, never content. METADATA_SCHEMA.md §2: "The sidecar
never contains extracted text. Text lives in the Markdown; the sidecar is provenance and
quality only, so it can be retained on a different schedule from content."

**The write condition is the decision.** §10 writes the sidecar when the job flag is
``always``, or automatically whenever any unit is not ``ok`` or any unit failed. The
rationale is worth keeping in view: "a clean born-digital conversion needs no sidecar for
consumption, but any degradation must be inspectable; silent degradation is prohibited by
D3." So the sidecar's *absence* is itself a signal — it means nothing went wrong.

Token counting has a subtlety §10 is precise about. The Anthropic ``count_tokens``
endpoint is used only "when vision egress is permitted for the job"; otherwise a local
approximation is recorded. A job the user set to zero egress must not phone home merely to
count its own output, and ``token_count_method`` records which was used either way, so a
number can never be mistaken for a more precise one than it is.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol
from uuid import UUID

from pdfepub2md import APPLICATION
from pdfepub2md.schemas import (
    AssembledDocument,
    ExtractionResult,
    ItemEntry,
    ItemUnit,
    ModelVersions,
    PageEntry,
    PageSignals,
    PageStatus,
    Route,
    SidecarMetadata,
    ToolVersions,
)
from pdfepub2md.schemas.sidecar import SCHEMA_VERSION, TokenCountMethod
from pdfepub2md.store.layout import Storage

STAGE_NAME = "sidecar_write"

#: §10's local approximation. Recorded as ``bytes/4`` so nobody mistakes it for a count.
LOCAL_METHOD: TokenCountMethod = "bytes/4"
API_METHOD: TokenCountMethod = "anthropic_count_tokens"

_BYTES_PER_TOKEN = 4


class TokenCounter(Protocol):
    """Counts tokens in the emitted Markdown.

    A seam so WP08 can supply the ``count_tokens`` implementation without this module
    acquiring an API client, and so a zero-egress job can be handed a counter that
    demonstrably cannot reach the network.
    """

    method: TokenCountMethod

    def count(self, markdown: str) -> int: ...


@dataclass(frozen=True, slots=True)
class LocalTokenCounter:
    """§10's fallback: bytes over four, no egress.

    Crude by construction and labelled as such. A real tokeniser would be more accurate but
    would either add a dependency or make a network call, and §10 asks for neither.
    """

    method: TokenCountMethod = LOCAL_METHOD

    def count(self, markdown: str) -> int:
        return len(markdown.encode("utf-8")) // _BYTES_PER_TOKEN


def should_write(results: tuple[ExtractionResult, ...], flag: str) -> bool:
    """§10's write condition.

    ``always`` writes unconditionally; ``auto`` writes exactly when something is worth
    inspecting. Note this keys on unit *status*, not on whether the file succeeded: a file
    that completed with one low-confidence page has degraded, and D3 requires that be
    visible.
    """
    if flag == "always":
        return True
    return any(result.status is not PageStatus.OK for result in results)


def build(
    *,
    document: AssembledDocument,
    results: tuple[ExtractionResult, ...],
    source_filename: str,
    source_sha256: str,
    output_filename: str,
    job_id: UUID,
    started_at: datetime,
    completed_at: datetime,
    signals: tuple[PageSignals, ...] = (),
    tool_versions: ToolVersions | None = None,
    model_versions: ModelVersions | None = None,
    counter: TokenCounter | None = None,
    warnings: tuple[str, ...] = (),
) -> SidecarMetadata:
    """Assemble the sidecar for one converted file."""
    counter = counter or LocalTokenCounter()
    is_pdf = not any(isinstance(result.unit, ItemUnit) for result in results)

    return SidecarMetadata(
        schema_version=SCHEMA_VERSION,
        source_filename=source_filename,
        source_sha256=source_sha256,
        format="pdf" if is_pdf else "epub",
        output_filename=output_filename,
        page_count=len(results) if is_pdf else None,
        spine_item_count=None if is_pdf else len(results),
        job_id=job_id,
        started_at=started_at,
        completed_at=completed_at,
        tool_versions=tool_versions or ToolVersions(application=APPLICATION),
        model_versions=model_versions,
        token_count=counter.count(document.markdown),
        token_count_method=counter.method,
        structural_map=document.structural_map,
        pages=[_page_entry(result, signals) for result in results] if is_pdf else None,
        items=None if is_pdf else [_item_entry(result) for result in results],
        warnings=list(warnings),
    )


def _page_entry(result: ExtractionResult, signals: tuple[PageSignals, ...]) -> PageEntry:
    """One PDF page.

    METADATA_SCHEMA.md §2: the routing signals are stored "precisely so threshold
    recalibration can replay decisions offline against real traffic without reprocessing
    files". That replay is the whole point of TEST_STRATEGY.md §4, so an entry without its
    signals would quietly disable the calibration method.
    """
    page = result.unit.page  # type: ignore[union-attr]
    recorded = signals[page - 1] if len(signals) >= page else _absent_signals()
    return PageEntry(
        page=page,
        route=result.route,
        status=result.status,
        signals=recorded,
        ocr_confidence=result.ocr_confidence,
        ocr_low_frac=result.ocr_low_frac,
        fabrication=result.fabrication,
        failure_reason=result.failure_reason,
    )


def _absent_signals() -> PageSignals:
    """Zeroed signals for a page whose inventory is unavailable.

    Only reachable when a caller omits ``signals`` entirely; the schema requires the field,
    and zeros are visibly not a measurement.
    """
    return PageSignals(
        chars=0, replacement_ratio=0.0, lexicon_hit_rate=0.0, image_coverage=0.0
    )


def _item_entry(result: ExtractionResult) -> ItemEntry:
    unit: ItemUnit = result.unit  # type: ignore[assignment]
    return ItemEntry(
        item_id=unit.item_id,
        href=unit.href,
        status=PageStatus.OK if result.status is PageStatus.OK else PageStatus.FAILED,
        failure_reason=result.failure_reason,
    )


def render(sidecar: SidecarMetadata) -> bytes:
    """The exact bytes to write.

    ``exclude_none`` is what implements METADATA_SCHEMA.md's "keys absent for tools not
    invoked" and the pdf/epub field split: an EPUB sidecar carrying ``"page_count": null``
    would claim a page count it does not have.
    """
    payload = sidecar.model_dump(mode="json", exclude_none=True)
    return (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def write(storage: Storage, file_sha256: str, stem: str, sidecar: SidecarMetadata) -> Path:
    """Write ``/out/{file_sha}/{stem}.metadata.json`` beside the Markdown."""
    directory = storage.out_dir(file_sha256)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{stem}.metadata.json"
    path.write_bytes(render(sidecar))
    return path


def tool_versions(
    *, pymupdf: str | None = None, tesseract: str | None = None, bs4: str | None = None
) -> ToolVersions:
    """Versions of the tools actually invoked (METADATA_SCHEMA.md §1).

    Only ``application`` is unconditional. A PDF sidecar naming a Tesseract version it
    never ran would misdescribe how its text was produced, which is exactly the provenance
    question the sidecar exists to answer.
    """
    return ToolVersions(
        application=APPLICATION, pymupdf=pymupdf, tesseract=tesseract, bs4=bs4
    )


def bs4_version() -> str:
    import bs4

    return str(bs4.__version__)


def route_used(results: tuple[ExtractionResult, ...], route: Route) -> bool:
    return any(result.route is route for result in results)
