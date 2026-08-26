"""VisionExtract — PIPELINE.md §6, decision D3.

Takes a page that OCR could not read confidently, transcribes it through the vision path,
and decides what the result is worth.

The rule that governs everything here, from §6: suspect content "is never silently accepted
as `ok`". Every branch below ends in a status the sidecar records and
OUTPUT_CONTRACT.md §9 flags inline. There is no path through this module that produces
unmarked doubtful text.
"""

from __future__ import annotations

from dataclasses import dataclass

from pdfepub2md.extract.ocr import OcrResult
from pdfepub2md.extract.vision.client import VisionClient, VisionRefused
from pdfepub2md.extract.vision.prompt import parse_legibility, strip_legibility
from pdfepub2md.extract.vision.signals import (
    DEFAULT_STATUS_THRESHOLDS,
    StatusThresholds,
    assign_status,
    compute,
    double_pass_diverges,
)
from pdfepub2md.pipeline import StageError
from pdfepub2md.schemas import ExtractionResult, PageStatus, ReasonCode, Route

STAGE_NAME = "vision_extract"


@dataclass(frozen=True, slots=True)
class VisionOutcome:
    """The extraction result plus the model identity the sidecar has to record."""

    result: ExtractionResult
    model: str | None = None
    prompt_version: str | None = None


def vision_disabled(page: int, ocr_confidence: float) -> ExtractionResult:
    """The ``allow_vision: false`` outcome (ARCHITECTURE.md §8).

    A page that would have escalated becomes FAILED ``vision_disabled`` — visible in the
    output and the sidecar, never silently downgraded to whatever OCR managed. §8 calls
    this "a zero-egress mode", and it is only trustworthy if the pages it costs you are
    named.

    The route is ``ocr``, not ``vision``. METADATA_SCHEMA.md defines ``route`` as the
    *final extraction route*, and this page never reached the vision stage — the escalation
    was refused before any request was formed. Recording ``vision`` would be wrong twice
    over: it would claim a stage ran that did not, and it would oblige the sidecar to name a
    ``model_versions`` for a model that never saw the page. No ``fabrication`` block either,
    for the same reason — there is nothing to have measured.
    """
    return ExtractionResult(
        unit={"page": page},
        route=Route.OCR,
        status=PageStatus.FAILED,
        markdown_fragment="",
        ocr_confidence=ocr_confidence,
        failure_reason=ReasonCode.VISION_DISABLED,
    )


def extract(
    page: int,
    image: bytes,
    ocr: OcrResult,
    ocr_confidence: float,
    client: VisionClient,
    *,
    context: str | None = None,
    strict: bool = False,
    double_pass: bool = False,
    thresholds: StatusThresholds = DEFAULT_STATUS_THRESHOLDS,
) -> VisionOutcome:
    """Transcribe an escalated page and assign its status.

    *strict* implements §6's rule that a ``suspect`` page becomes FAILED rather than being
    included with a flag. *double_pass* runs a second independent transcription and marks
    the page suspect if the two diverge — off by default because it doubles the cost of
    every escalated page (RISKS.md R3).
    """
    try:
        response = client.transcribe(image, context)
    except VisionRefused:
        return VisionOutcome(_failed(page, ocr_confidence, ReasonCode.VISION_REFUSED))
    except StageError as error:
        # Transient failures have already exhausted their retries by the time they arrive
        # here; §6 maps an exhausted call to page FAILED `vision_failed`.
        del error
        return VisionOutcome(_failed(page, ocr_confidence, ReasonCode.VISION_FAILED))

    transcription = strip_legibility(response.text)
    signals = compute(ocr.text, transcription)
    status = assign_status(signals, ocr_confidence, thresholds)

    if double_pass and status is not PageStatus.SUSPECT:
        status = _apply_double_pass(
            transcription, image, ocr_confidence, client, context, status
        )

    if status is PageStatus.SUSPECT and strict:
        # §6: with strict on, suspect content does not reach the document at all.
        return VisionOutcome(
            _failed(page, ocr_confidence, ReasonCode.VISION_FAILED, signals=signals),
            model=response.model,
            prompt_version=response.prompt_version,
        )

    return VisionOutcome(
        ExtractionResult(
            unit={"page": page},
            route=Route.VISION,
            status=status,
            markdown_fragment=transcription,
            ocr_confidence=ocr_confidence,
            fabrication=signals,
        ),
        model=response.model,
        prompt_version=response.prompt_version,
    )


def _apply_double_pass(
    first: str,
    image: bytes,
    ocr_confidence: float,
    client: VisionClient,
    context: str | None,
    status: PageStatus,
) -> PageStatus:
    """§6's optional second pass.

    Two independent readings of legible text agree closely; two independent *inventions* do
    not, because nothing on the page constrains them to the same words. A failure of the
    second call is not made fatal — the first transcription and its signals are still
    valid, and losing them because a retry did not land would trade information for none.
    """
    del ocr_confidence
    try:
        second = client.transcribe(image, context)
    except StageError:
        return status
    if double_pass_diverges(first, strip_legibility(second.text)):
        return PageStatus.SUSPECT
    return status


def _failed(
    page: int,
    ocr_confidence: float,
    reason: ReasonCode,
    signals: object | None = None,
) -> ExtractionResult:
    """A failed vision page.

    ``fabrication`` is required whenever the route is vision (INTERFACES.md §4), so a
    failure still carries the field — with the real signals when they were computed, and
    zeros when the call never returned anything to measure.
    """
    return ExtractionResult(
        unit={"page": page},
        route=Route.VISION,
        status=PageStatus.FAILED,
        markdown_fragment="",
        ocr_confidence=ocr_confidence,
        fabrication=signals
        or {"ocr_vision_agreement": 0.0, "length_ratio": None, "illegible_marks": 0},
        failure_reason=reason,
    )


def legibility_of(response_text: str) -> str | None:
    """The model's own legibility declaration, for diagnostics."""
    return parse_legibility(response_text)
