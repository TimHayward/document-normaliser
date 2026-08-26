"""What happens to a page routed away from the text layer (PIPELINE.md §5 and §6).

One place owns the whole OCR-and-maybe-vision decision, because the branches interact and
splitting them across callers is how a page ends up escalating twice or not at all.

The path, per §5:

    render at 300 dpi → OCR → assess
        empty      → anchor only, status ok — but only for a page with no ink on it,
                     because a destroyed scan reads empty too (RISKS.md R13)
        accept     → keep the OCR text, status ok
        flag       → keep the OCR text, status low_confidence, spend nothing
        escalate   → vision, or FAILED vision_disabled when egress is off

Escalation is reachable only from here, and only from the escalate verdict. RISKS.md R4
counts that as one of the structural caps on vision cost: there is no direct-to-vision
route anywhere in the system.
"""

from __future__ import annotations

from dataclasses import dataclass

from pdfepub2md.extract.ocr import OcrEngine, OcrThresholds, OcrVerdict, assess
from pdfepub2md.extract.vision import VisionClient, extract, vision_disabled
from pdfepub2md.extract.vision.signals import DEFAULT_STATUS_THRESHOLDS, StatusThresholds
from pdfepub2md.pipeline import DeterministicError, StageError
from pdfepub2md.schemas import ExtractionResult, PageStatus, ReasonCode, Route

DEFAULT_OCR_THRESHOLDS = OcrThresholds()


@dataclass(frozen=True, slots=True)
class ScannedOutcome:
    """The page result, plus the model identity if the vision path ran."""

    result: ExtractionResult
    model: str | None = None
    prompt_version: str | None = None

    @property
    def used_vision(self) -> bool:
        return self.result.route is Route.VISION


def convert_scanned_page(
    page: int,
    image: bytes,
    engine: OcrEngine,
    *,
    image_coverage: float,
    vision: VisionClient | None = None,
    allow_vision: bool = True,
    strict: bool = False,
    double_pass: bool = False,
    context: str | None = None,
    ocr_thresholds: OcrThresholds = DEFAULT_OCR_THRESHOLDS,
    status_thresholds: StatusThresholds = DEFAULT_STATUS_THRESHOLDS,
) -> ScannedOutcome:
    """Run §5, escalating to §6 only when §5 says to."""
    try:
        recognised = engine.recognise(image)
    except StageError as error:
        # §5 classes a Tesseract process failure transient; by the time it reaches here the
        # retries are spent, and the page fails rather than the file.
        del error
        return ScannedOutcome(_failed(page, ReasonCode.TEXT_EXTRACT_ERROR))

    metrics = assess(recognised, ocr_thresholds, image_coverage=image_coverage)

    if metrics.verdict is OcrVerdict.EMPTY:
        # §5: a blank page emits its anchor and nothing else. Nothing is wrong with it;
        # there is simply nothing on it, and `image_coverage` is what established that
        # rather than the mere absence of recognised words (R13).
        return ScannedOutcome(_ocr_result(page, "", PageStatus.OK, metrics.page_conf, 0.0))

    if metrics.verdict is OcrVerdict.ACCEPT:
        return ScannedOutcome(
            _ocr_result(page, recognised.text, PageStatus.OK, metrics.page_conf, metrics.low_frac)
        )

    if metrics.verdict is OcrVerdict.FLAG:
        # The band that costs nothing: doubtful text, kept and marked.
        return ScannedOutcome(
            _ocr_result(
                page,
                recognised.text,
                PageStatus.LOW_CONFIDENCE,
                metrics.page_conf,
                metrics.low_frac,
            )
        )

    # Escalation — the only branch that spends money.
    if not allow_vision or vision is None:
        return ScannedOutcome(vision_disabled(page, metrics.page_conf))

    outcome = extract(
        page,
        image,
        recognised,
        metrics.page_conf,
        vision,
        context=context,
        strict=strict,
        double_pass=double_pass,
        thresholds=status_thresholds,
    )
    return ScannedOutcome(
        result=outcome.result, model=outcome.model, prompt_version=outcome.prompt_version
    )


def _ocr_result(
    page: int, text: str, status: PageStatus, confidence: float, low_frac: float
) -> ExtractionResult:
    return ExtractionResult(
        unit={"page": page},
        route=Route.OCR,
        status=status,
        markdown_fragment=text,
        ocr_confidence=confidence,
        ocr_low_frac=low_frac,
    )


def _failed(page: int, reason: ReasonCode) -> ExtractionResult:
    return ExtractionResult(
        unit={"page": page},
        route=Route.OCR,
        status=PageStatus.FAILED,
        markdown_fragment="",
        failure_reason=reason,
    )


def unavailable(page: int) -> ExtractionResult:
    """No OCR engine is installed.

    Distinct from ``vision_disabled``, which means the user switched egress off. This means
    the deployment is missing a prerequisite, and conflating the two would tell the user
    they had made a choice they never made.
    """
    raise DeterministicError(
        f"page {page} needs OCR but no engine is available", reason="text_extract_error"
    )
