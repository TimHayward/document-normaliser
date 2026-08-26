"""OcrExtract — PIPELINE.md §5, decision D2 part 2.

Render at 300 dpi, run Tesseract, compute two confidence figures, and decide between
accepting the text, flagging it, or escalating to the vision path.

The arithmetic and the decision are separated from the engine on purpose. The engine is a
subprocess that may not be installed; the decision is where D3's cost and correctness live,
and it must be testable without a binary present. :class:`OcrEngine` is the seam, mirroring
the ``PdfReader`` seam that confines PyMuPDF.

§5's acceptance bands, all ASSUMPTION operating points calibrated per TEST_STRATEGY.md §4:

- ``page_conf >= 85 and low_frac <= 0.10`` → ``ok``
- ``70 <= page_conf < 85`` → ``low_confidence``, **no escalation**
- ``page_conf < 70 or low_frac > 0.25`` → escalate to VisionExtract

The middle band is the one worth noticing: a page can be flagged as doubtful without
costing anything. Escalation is the only branch that spends money, and RISKS.md R4 counts
on it being reachable *only* from here.

A page that yields *no* words is decided separately, on ``image_coverage`` rather than on
confidence figures computed over an empty set. RISKS.md R13: "nothing on the page" and
"nothing legible on the page" are the same observation from Tesseract and opposite
outcomes, and only the page's ink can tell them apart.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

#: §5 renders at this resolution before OCR.
RENDER_DPI = 300

#: Tesseract reports per-word confidence 0-100, using -1 for rows that carry no word
#: (page, block and paragraph rows). Verified in ARCHITECTURE.md §5; including the
#: sentinels would drag every page's mean towards nonsense.
NO_WORD_CONFIDENCE = -1

#: §5: "low_frac: fraction of words with conf < 60".
LOW_WORD_CONFIDENCE = 60


@dataclass(frozen=True, slots=True)
class OcrWord:
    """One recognised word and its confidence."""

    text: str
    confidence: float


@dataclass(frozen=True, slots=True)
class OcrResult:
    """Raw engine output for one page, before any judgement is applied."""

    words: tuple[OcrWord, ...]

    @property
    def text(self) -> str:
        return " ".join(word.text for word in self.words if word.text.strip())

    @property
    def is_empty(self) -> bool:
        """§5's "empty render" case: nothing legible came back."""
        return not any(word.text.strip() for word in self.words)


class OcrEngine(Protocol):
    """The only interface Tesseract may be called through.

    Same reasoning as the ``PdfReader`` seam: the engine is an external process with its
    own licence and availability, and the pipeline should depend on the *shape* of its
    output rather than on the process being there. It also makes every band in
    :func:`assess` testable without installing anything.
    """

    tool_version: str

    def recognise(self, image: bytes) -> OcrResult: ...


@dataclass(frozen=True, slots=True)
class OcrThresholds:
    """§5's acceptance bands. ASSUMPTION values; the sweep varies them."""

    accept_confidence: float = 85.0
    accept_low_frac: float = 0.10
    flag_confidence: float = 70.0
    escalate_low_frac: float = 0.25

    blank_image_coverage: float = 0.10
    """Below this, a page that recognised nothing is believed to be blank (R13).

    An order of magnitude above every blank page measured (0.000) and an order of magnitude
    below every scan (0.987), so it is not a knob so much as a statement that the two
    populations do not overlap. §4's decorative-image floor is 1% of page area, so a page
    carrying nothing but a logo still counts as blank.
    """


DEFAULT_OCR_THRESHOLDS = OcrThresholds()


class OcrVerdict(StrEnum):
    """What §5 decided to do with the page."""

    ACCEPT = "accept"
    FLAG = "flag"
    """Keep the text, mark it ``low_confidence``, and spend nothing."""

    ESCALATE = "escalate"
    """Hand the page to the vision path. The only branch that costs money."""

    EMPTY = "empty"
    """The page is blank. §5: emit the anchor only, at status ``ok``.

    Reached only when the page carries no image to have read. A page covered in ink that
    recognised nothing escalates instead — see R13, and do not restore the shortcut.
    """


@dataclass(frozen=True, slots=True)
class OcrMetrics:
    """The two figures §5 computes, plus the verdict they imply."""

    page_conf: float
    low_frac: float
    verdict: OcrVerdict
    word_count: int


def page_confidence(result: OcrResult) -> float:
    """Mean confidence over words with conf >= 0 (§5).

    The sentinel rows are excluded rather than clamped: a -1 means "this row is not a
    word", not "this word scored zero", and averaging it in would understate every page in
    proportion to how many blocks it happens to have.
    """
    scored = [word.confidence for word in result.words if word.confidence >= 0]
    return sum(scored) / len(scored) if scored else 0.0


def low_fraction(result: OcrResult) -> float:
    """Fraction of scored words below confidence 60 (§5).

    Measured against scored words only, for the same reason. A page whose mean is
    respectable can still be mostly guesswork concentrated in a few regions, which is what
    this figure exists to catch.
    """
    scored = [word.confidence for word in result.words if word.confidence >= 0]
    if not scored:
        return 0.0
    return sum(1 for value in scored if value < LOW_WORD_CONFIDENCE) / len(scored)


def assess(
    result: OcrResult,
    thresholds: OcrThresholds = DEFAULT_OCR_THRESHOLDS,
    *,
    image_coverage: float,
) -> OcrMetrics:
    """Apply §5's bands to one page's OCR output.

    Rule order matters and is not the order §5 lists them in. Acceptance is strictest, so
    it is tested first; escalation is tested next because its ``low_frac`` clause can fire
    on a page whose mean confidence sits in the flag band; anything left is flagged. Testing
    the flag band before the escalate clause would strand high-mean, high-``low_frac`` pages
    at ``low_confidence`` and quietly suppress the escalation §5 asks for.

    ``image_coverage`` comes from the same PageSignals that drove routing and is required
    rather than defaulted: a caller that does not know how much ink is on the page cannot
    decide what an empty result means, and silently guessing "blank" is the R13 bug.
    """
    if result.is_empty:
        if image_coverage < thresholds.blank_image_coverage:
            return OcrMetrics(page_conf=0.0, low_frac=0.0, verdict=OcrVerdict.EMPTY, word_count=0)
        # Ink on the page and not one word read from it. page_conf of 0 already puts this
        # below every flag band; the only thing that ever rescued it was the assumption
        # that silence meant emptiness (R13).
        return OcrMetrics(
            page_conf=0.0, low_frac=0.0, verdict=OcrVerdict.ESCALATE, word_count=0
        )

    confidence = page_confidence(result)
    low = low_fraction(result)
    words = sum(1 for word in result.words if word.text.strip())

    if confidence >= thresholds.accept_confidence and low <= thresholds.accept_low_frac:
        verdict = OcrVerdict.ACCEPT
    elif confidence < thresholds.flag_confidence or low > thresholds.escalate_low_frac:
        verdict = OcrVerdict.ESCALATE
    else:
        verdict = OcrVerdict.FLAG

    return OcrMetrics(
        page_conf=confidence, low_frac=low, verdict=verdict, word_count=words
    )
