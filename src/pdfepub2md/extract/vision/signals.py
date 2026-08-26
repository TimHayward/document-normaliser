"""Fabrication signals and status assignment — PIPELINE.md §6, decision D3.

This is the module D3 exists for. The vision path is asked to read pages that deterministic
OCR could barely read, and the failure mode being guarded against is not a garbled
transcription — it is a *fluent* one. A model handed an illegible page can produce
confident, plausible, entirely invented text, and nothing about the output itself looks
wrong.

§6's three signals, computed on return:

- ``ocr_vision_agreement`` — F1 over lowercased word multisets between the Tesseract output
  and the vision output, digits compared strictly.
- ``length_ratio`` — vision word count over OCR word count; null when the OCR count is 0.
- ``illegible_marks`` — count of ``⟦illegible⟧`` tokens.

And the signature that matters, from §6: agreement below 0.50, **no** admitted illegibility,
and OCR confidence below 40. That combination says the model produced fluent text from a
page the deterministic engine could barely read, while claiming no difficulty at all. Each
condition alone is unremarkable; together they are the fabrication signature.

RISKS.md R3 is honest about the limit: this cannot catch a plausible substitution that
happens to agree with noisy OCR tokens. What it can do is guarantee no page is ever
*silently* accepted.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from pdfepub2md.contract.rules import ILLEGIBLE
from pdfepub2md.schemas import FabricationSignals, PageStatus, downgrade

#: §6 status thresholds. ASSUMPTION operating points, calibrated per TEST_STRATEGY.md §4.
AGREEMENT_OK = 0.60
AGREEMENT_SUSPECT = 0.50
SUSPECT_OCR_CONFIDENCE = 40.0
LENGTH_RATIO_BOUNDS = (0.5, 2.0)

#: §6's optional double-pass control: normalised word-level edit distance above this
#: between two independent transcriptions makes the page suspect.
DOUBLE_PASS_DIVERGENCE = 0.15

#: A numeric run keeps its internal separators, so ``4,120`` is one token rather than
#: ``4`` and ``120``. Splitting on the separator would make ``4,120`` and ``4.120``
#: identical token multisets — a misread decimal point, which is among the most damaging
#: fabrications possible in a ledger, would have scored as perfect agreement. The numeric
#: alternative is tried first so it wins at a digit; ``COVID19`` still matches whole.
_WORD_RE = re.compile(r"\d(?:[.,:/'-]?\d)*|[^\W_]+", re.UNICODE)
_DIGIT_RE = re.compile(r"\d")


def words(text: str) -> list[str]:
    """Comparable tokens.

    Lowercased, except that any token containing a digit keeps its case and form. §6 says
    "digits compared strictly", and the reason is specific: a misread digit is the most
    damaging fabrication in a ledger, an invoice or a table of results, and case-folding a
    figure would let ``4,120`` and ``4.120`` look more alike than they are.
    """
    found = _WORD_RE.findall(text.replace(ILLEGIBLE, " "))
    return [token if _DIGIT_RE.search(token) else token.lower() for token in found]


def agreement(ocr_text: str, vision_text: str) -> float:
    """F1 over word multisets (§6).

    Multisets, not sets: a page where the model repeated one correct word forty times
    should not score as well as one that reproduced forty distinct correct words. F1 rather
    than plain overlap because precision and recall fail differently here — a model that
    invents *extra* text and one that drops half the page are both wrong, and a
    one-directional measure would excuse one of them.
    """
    ocr_words = Counter(words(ocr_text))
    vision_words = Counter(words(vision_text))
    if not ocr_words or not vision_words:
        return 0.0

    shared = sum((ocr_words & vision_words).values())
    if shared == 0:
        return 0.0

    precision = shared / sum(vision_words.values())
    recall = shared / sum(ocr_words.values())
    return 2 * precision * recall / (precision + recall)


def length_ratio(ocr_text: str, vision_text: str) -> float | None:
    """Vision word count over OCR word count; ``None`` when OCR read nothing.

    §6 calls this "∞-safe". Null is not a sentinel to be treated as zero later: when the
    OCR count is 0 the ratio is undefined, and recording a number would invite downstream
    maths to act on a measurement that was never taken.
    """
    ocr_count = len(words(ocr_text))
    if ocr_count == 0:
        return None
    return len(words(vision_text)) / ocr_count


def illegible_marks(vision_text: str) -> int:
    """Count of the marks the prompt requires for unreadable regions."""
    return vision_text.count(ILLEGIBLE)


def compute(ocr_text: str, vision_text: str) -> FabricationSignals:
    """All three §6 signals for one page."""
    return FabricationSignals(
        ocr_vision_agreement=agreement(ocr_text, vision_text),
        length_ratio=length_ratio(ocr_text, vision_text),
        illegible_marks=illegible_marks(vision_text),
    )


@dataclass(frozen=True, slots=True)
class StatusThresholds:
    agreement_ok: float = AGREEMENT_OK
    agreement_suspect: float = AGREEMENT_SUSPECT
    suspect_ocr_confidence: float = SUSPECT_OCR_CONFIDENCE
    length_bounds: tuple[float, float] = LENGTH_RATIO_BOUNDS


DEFAULT_STATUS_THRESHOLDS = StatusThresholds()


def assign_status(
    signals: FabricationSignals,
    ocr_confidence: float,
    thresholds: StatusThresholds = DEFAULT_STATUS_THRESHOLDS,
) -> PageStatus:
    """§6's status assignment, including the length-ratio downgrade.

    Order follows §6: corroboration first, then admitted difficulty, then the fabrication
    signature, and finally the length sanity check as a one-step downgrade applied to
    whatever the first three concluded.

    Note what the middle rule buys. A page where the model *said* it could not read
    something is treated more kindly than one where it said nothing — admitted difficulty is
    evidence of honesty, and the prompt asks for it precisely so that its absence becomes
    informative.
    """
    if signals.ocr_vision_agreement >= thresholds.agreement_ok:
        status = PageStatus.OK
    elif signals.illegible_marks >= 1:
        status = PageStatus.LOW_CONFIDENCE
    elif (
        signals.ocr_vision_agreement < thresholds.agreement_suspect
        and ocr_confidence < thresholds.suspect_ocr_confidence
    ):
        # The fabrication signature: fluent text from a page OCR could barely read, with
        # no admission of difficulty.
        status = PageStatus.SUSPECT
    else:
        status = PageStatus.LOW_CONFIDENCE

    if _length_is_implausible(signals.length_ratio, thresholds.length_bounds):
        status = downgrade(status)
    return status


def _length_is_implausible(ratio: float | None, bounds: tuple[float, float]) -> bool:
    """§6 downgrades one step when the ratio falls outside [0.5, 2.0], "when non-null".

    A null ratio does not downgrade. OCR reading nothing is already what sent the page
    here, and treating "unmeasurable" as "bad" would penalise every page on the route for
    the condition that defines it.
    """
    if ratio is None:
        return False
    low, high = bounds
    return ratio < low or ratio > high


def double_pass_diverges(
    first: str, second: str, limit: float = DOUBLE_PASS_DIVERGENCE
) -> bool:
    """§6's optional control: do two independent transcriptions disagree?

    Normalised word-level edit distance above *limit* makes the page suspect. Two
    independent readings of legible text agree closely; two independent *inventions* do
    not, because there is nothing on the page constraining them to the same words. That is
    what makes this a fabrication test rather than a reliability test.

    Off by default. §6 notes it doubles the cost of escalated pages, and RISKS.md R3 defers
    the default to the user once the measured escalation rate is known.
    """
    first_words = words(first)
    second_words = words(second)
    if not first_words and not second_words:
        return False

    distance = _edit_distance(first_words, second_words)
    return distance / max(len(first_words), len(second_words)) > limit


def _edit_distance(first: list[str], second: list[str]) -> int:
    """Levenshtein distance over word sequences.

    Two rows suffice: the full matrix is never inspected, and a page of text against a page
    of text would otherwise allocate a matrix for no purpose.
    """
    if not first:
        return len(second)
    if not second:
        return len(first)

    previous = list(range(len(second) + 1))
    for index, left in enumerate(first, start=1):
        current = [index]
        for offset, right in enumerate(second, start=1):
            current.append(
                min(
                    previous[offset] + 1,
                    current[offset - 1] + 1,
                    previous[offset - 1] + (left != right),
                )
            )
        previous = current
    return previous[-1]
