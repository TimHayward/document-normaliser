"""WP08: fabrication controls and the vision path (PIPELINE.md §6, decision D3).

The package the framework calls its highest-risk area. Everything here runs offline against
cassettes; no test in this file can reach the network, which is what makes
TEST_STRATEGY.md §2's zero-egress claim a property rather than a hope.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pdfepub2md.contract.rules import ILLEGIBLE
from pdfepub2md.extract.ocr import OcrResult, OcrWord
from pdfepub2md.extract.vision import (
    PROMPT_VERSION,
    CassetteClient,
    StatusThresholds,
    VisionResponse,
    agreement,
    assign_status,
    cassette_key,
    compute,
    double_pass_diverges,
    extract,
    illegible_marks,
    length_ratio,
    parse_legibility,
    strip_legibility,
    vision_disabled,
)
from pdfepub2md.extract.vision.prompt import EXTRACTION_PROMPT
from pdfepub2md.schemas import FabricationSignals, PageStatus, ReasonCode, Route

IMAGE = b"\x89PNG\r\n\x1a\npretend-page"

#: What a degraded scan yields: real words, badly read.
OCR_TEXT = "The ledger entry for March records a payment of shillings against the account"


def ocr(text: str = OCR_TEXT) -> OcrResult:
    return OcrResult(words=tuple(OcrWord(text=word, confidence=40.0) for word in text.split()))


def cassette(tmp_path: Path, text: str, model: str = "claude-opus-5") -> CassetteClient:
    client = CassetteClient(directory=tmp_path, model=model)
    client.save(IMAGE, VisionResponse(text=text, model=model))
    return client


# --- agreement ------------------------------------------------------------------------


def test_identical_text_agrees_completely() -> None:
    assert agreement(OCR_TEXT, OCR_TEXT) == 1.0


def test_unrelated_text_does_not_agree() -> None:
    assert agreement(OCR_TEXT, "entirely different prose about something else") < 0.2


def test_agreement_is_over_multisets_not_sets() -> None:
    """A page where one correct word was repeated forty times must not score as well as
    one that reproduced forty distinct correct words."""
    repeated = agreement("alpha beta gamma delta", "alpha alpha alpha alpha")
    distinct = agreement("alpha beta gamma delta", "alpha beta gamma delta")
    assert repeated < distinct


def test_agreement_penalises_invented_extra_text() -> None:
    """F1, not one-directional overlap: a model that reproduces the page *and* invents a
    paragraph is wrong, and recall alone would score it perfectly."""
    faithful = agreement(OCR_TEXT, OCR_TEXT)
    padded = agreement(OCR_TEXT, OCR_TEXT + " " + " ".join(f"invented{n}" for n in range(40)))
    assert padded < faithful


def test_agreement_penalises_dropped_text() -> None:
    assert agreement(OCR_TEXT, "The ledger") < agreement(OCR_TEXT, OCR_TEXT)


def test_digits_are_compared_strictly() -> None:
    """§6: "digits compared strictly". A misread figure is the most damaging fabrication in
    a ledger or a table of results, so case-folding must not make two figures look alike."""
    assert agreement("payment of 4,120 shillings", "payment of 4.120 shillings") < 1.0
    assert agreement("payment of 4,120 shillings", "payment of 4,120 shillings") == 1.0


def test_case_is_folded_for_words_but_not_figures() -> None:
    assert agreement("The Ledger", "the ledger") == 1.0


def test_illegible_marks_do_not_count_as_words() -> None:
    """The marker is metadata about the transcription, not a word in it."""
    assert agreement("the ledger entry", f"the {ILLEGIBLE} ledger entry") == 1.0


# --- length ratio ---------------------------------------------------------------------


def test_length_ratio_compares_word_counts() -> None:
    assert length_ratio("one two three four", "one two") == 0.5


def test_length_ratio_is_null_when_ocr_read_nothing() -> None:
    """§6 calls this "∞-safe". Null is not a sentinel to be treated as zero later: the
    ratio is undefined, and a number would invite maths on a measurement never taken."""
    assert length_ratio("", "the model produced this") is None


def test_illegible_marks_are_counted() -> None:
    assert illegible_marks(f"a {ILLEGIBLE} b {ILLEGIBLE} c") == 2


# --- status assignment ----------------------------------------------------------------


def signals(
    agreement_score: float, marks: int = 0, ratio: float | None = 1.0
) -> FabricationSignals:
    return FabricationSignals(
        ocr_vision_agreement=agreement_score, length_ratio=ratio, illegible_marks=marks
    )


def test_corroborated_text_is_ok() -> None:
    """§6: agreement >= 0.60 means vision corroborates the degraded OCR."""
    assert assign_status(signals(0.60), ocr_confidence=35.0) is PageStatus.OK


def test_admitted_difficulty_is_low_confidence_not_suspect() -> None:
    """§6: the model acknowledged difficulty, which is plausible on a poor scan.

    This is the rule that makes the illegibility protocol worth having — admitted
    difficulty is evidence of honesty, so its absence becomes informative.
    """
    assert assign_status(signals(0.30, marks=3), ocr_confidence=20.0) is PageStatus.LOW_CONFIDENCE


def test_the_fabrication_signature_is_suspect() -> None:
    """§6's core rule, and the reason D3 exists: fluent text from a page deterministic OCR
    could barely read, with no admission of difficulty."""
    assert assign_status(signals(0.30, marks=0), ocr_confidence=30.0) is PageStatus.SUSPECT


@pytest.mark.parametrize(
    ("agreement_score", "marks", "confidence", "why"),
    [
        (0.55, 0, 30.0, "agreement above the suspect threshold"),
        (0.30, 1, 30.0, "the model admitted difficulty"),
        (0.30, 0, 45.0, "OCR read the page well enough to disagree meaningfully"),
    ],
)
def test_all_three_conditions_are_required_for_suspect(
    agreement_score: float, marks: int, confidence: float, why: str
) -> None:
    """Each condition alone is unremarkable; only the combination is the signature.

    A rule that fired on any one of them would flood the output with false suspicion and
    train users to ignore the flag.
    """
    assert assign_status(signals(agreement_score, marks), confidence) is not PageStatus.SUSPECT, why


def test_implausible_length_downgrades_one_step() -> None:
    """§6: a ratio outside [0.5, 2.0] downgrades ok → low_confidence → suspect."""
    assert assign_status(signals(0.90, ratio=3.0), ocr_confidence=30.0) is PageStatus.LOW_CONFIDENCE
    assert assign_status(signals(0.55, ratio=0.2), ocr_confidence=50.0) is PageStatus.SUSPECT


def test_a_null_ratio_does_not_downgrade() -> None:
    """OCR reading nothing is what sent the page here; treating "unmeasurable" as "bad"
    would penalise every page on the route for the condition that defines it."""
    assert assign_status(signals(0.90, ratio=None), ocr_confidence=30.0) is PageStatus.OK


def test_downgrade_never_reaches_failed() -> None:
    """§6 assigns failure by explicit condition, never by downgrade."""
    assert assign_status(signals(0.30, ratio=9.0), ocr_confidence=10.0) is PageStatus.SUSPECT


def test_thresholds_are_injectable_for_the_sweep() -> None:
    strict = StatusThresholds(agreement_ok=0.95)
    assert assign_status(signals(0.90), 30.0) is PageStatus.OK
    assert assign_status(signals(0.90), 30.0, strict) is not PageStatus.OK


# --- double pass ----------------------------------------------------------------------


def test_two_faithful_readings_agree() -> None:
    assert not double_pass_diverges(OCR_TEXT, OCR_TEXT)


def test_two_inventions_diverge() -> None:
    """§6's optional control. Two independent readings of legible text agree closely; two
    independent *inventions* do not, because nothing on the page constrains them."""
    first = "The ledger entry for March records a payment of forty shillings"
    second = "The account book for April notes a receipt of twelve guineas"
    assert double_pass_diverges(first, second)


def test_minor_variation_does_not_diverge() -> None:
    """The threshold is 0.15 normalised distance, not exact equality — two honest readings
    of a poor scan will differ in a word or two."""
    first = "the ledger entry for march records a payment of forty shillings today"
    second = "the ledger entry for march records a payment of forty shillings now"
    assert not double_pass_diverges(first, second)


# --- the prompt -----------------------------------------------------------------------


def test_the_prompt_carries_the_illegibility_protocol() -> None:
    """D3 depends on it: without the instruction, zero illegible marks would mean nothing
    and the status rules would be measuring noise."""
    assert ILLEGIBLE in EXTRACTION_PROMPT
    assert "Never guess a word" in EXTRACTION_PROMPT


def test_the_prompt_is_versioned() -> None:
    assert PROMPT_VERSION == "extract-v1"


@pytest.mark.parametrize("value", ["full", "partial", "poor"])
def test_legibility_is_parsed(value: str) -> None:
    assert parse_legibility(f"Some text.\n\nLEGIBILITY: {value}") == value


def test_a_missing_legibility_line_is_not_an_error() -> None:
    """The signals do not depend on it; failing a page over a formatting slip would be a
    worse outcome than losing the corroboration."""
    assert parse_legibility("Some text with no declaration") is None


def test_the_legibility_line_is_stripped_from_the_transcription() -> None:
    """It is metadata about the transcription, not part of it — leaving it in would put a
    bare LEGIBILITY line into the emitted document."""
    assert strip_legibility("The text.\n\nLEGIBILITY: partial") == "The text."


# --- cassettes ------------------------------------------------------------------------


def test_a_cassette_replays_without_network(tmp_path: Path) -> None:
    client = cassette(tmp_path, "The ledger entry.")
    assert client.transcribe(IMAGE).text == "The ledger entry."


def test_a_missing_cassette_fails_rather_than_falling_through(tmp_path: Path) -> None:
    """If an absent recording could silently reach the API, "the suite makes no network
    calls" would be a hope rather than a property."""
    client = CassetteClient(directory=tmp_path)
    with pytest.raises(Exception, match="no cassette"):
        client.transcribe(IMAGE)


def test_a_prompt_change_invalidates_every_cassette() -> None:
    """Intended: §6 versions the prompt so old transcriptions are not reused under new
    instructions."""
    first = cassette_key(IMAGE, "claude-opus-5", "extract-v1")
    second = cassette_key(IMAGE, "claude-opus-5", "extract-v2")
    assert first != second


def test_a_model_change_invalidates_the_cassette() -> None:
    assert cassette_key(IMAGE, "claude-opus-5", PROMPT_VERSION) != cassette_key(
        IMAGE, "~anthropic/claude-opus-latest", PROMPT_VERSION
    )


# --- the stage ------------------------------------------------------------------------


def test_a_corroborated_page_is_extracted(tmp_path: Path) -> None:
    outcome = extract(31, IMAGE, ocr(), 35.0, cassette(tmp_path, OCR_TEXT))
    assert outcome.result.status is PageStatus.OK
    assert outcome.result.route is Route.VISION
    assert outcome.result.markdown_fragment == OCR_TEXT


def test_a_fabricated_page_is_marked_suspect(tmp_path: Path) -> None:
    """F07's fabrication assertion, as a unit: fluent invented prose over a page OCR could
    barely read, with no admission of difficulty."""
    invented = "The committee resolved unanimously to adjourn until the following spring."
    outcome = extract(31, IMAGE, ocr(), 30.0, cassette(tmp_path, invented))
    assert outcome.result.status is PageStatus.SUSPECT


def test_suspect_content_is_never_silently_accepted(tmp_path: Path) -> None:
    """§6's governing rule. The status is recorded and OUTPUT_CONTRACT.md §9 flags it
    inline; there is no path producing unmarked doubtful text."""
    invented = "The committee resolved unanimously to adjourn until the following spring."
    outcome = extract(31, IMAGE, ocr(), 30.0, cassette(tmp_path, invented))
    assert outcome.result.status is not PageStatus.OK
    assert outcome.result.fabrication is not None


def test_strict_mode_fails_a_suspect_page(tmp_path: Path) -> None:
    """§6: with strict on, suspect content does not reach the document at all."""
    invented = "The committee resolved unanimously to adjourn until the following spring."
    outcome = extract(31, IMAGE, ocr(), 30.0, cassette(tmp_path, invented), strict=True)
    assert outcome.result.status is PageStatus.FAILED
    assert outcome.result.failure_reason is ReasonCode.VISION_FAILED
    assert outcome.result.markdown_fragment == ""


def test_strict_mode_leaves_a_good_page_alone(tmp_path: Path) -> None:
    outcome = extract(31, IMAGE, ocr(), 35.0, cassette(tmp_path, OCR_TEXT), strict=True)
    assert outcome.result.status is PageStatus.OK


def test_a_refusal_fails_the_page_deterministically(tmp_path: Path) -> None:
    """§6: a content refusal is deterministic and maps to ``vision_refused``. Retrying
    would spend money to be declined again."""
    path = tmp_path / f"{cassette_key(IMAGE, 'claude-opus-5', PROMPT_VERSION)}.json"
    path.write_text(json.dumps({"refused": True, "reason": "declined"}), encoding="utf-8")

    outcome = extract(31, IMAGE, ocr(), 30.0, CassetteClient(directory=tmp_path))
    assert outcome.result.status is PageStatus.FAILED
    assert outcome.result.failure_reason is ReasonCode.VISION_REFUSED


def test_the_model_that_answered_is_recorded(tmp_path: Path) -> None:
    """RISKS.md R2: a router's floating alias would otherwise hide a model change from
    TEST_STRATEGY.md §4's re-sweep trigger."""
    client = CassetteClient(directory=tmp_path, model="~anthropic/claude-opus-latest")
    client.save(IMAGE, VisionResponse(text=OCR_TEXT, model="claude-opus-5-20260101"))

    outcome = extract(31, IMAGE, ocr(), 35.0, client)
    assert outcome.model == "claude-opus-5-20260101"
    assert outcome.prompt_version == PROMPT_VERSION


def test_vision_disabled_fails_the_page_visibly() -> None:
    """ARCHITECTURE.md §8's zero-egress mode is only trustworthy if the pages it costs are
    named, so the page fails rather than quietly keeping whatever OCR managed."""
    result = vision_disabled(31, 30.0)
    assert result.status is PageStatus.FAILED
    assert result.failure_reason is ReasonCode.VISION_DISABLED


def test_every_vision_result_carries_its_conditional_fields(tmp_path: Path) -> None:
    """INTERFACES.md §4: route vision requires both ``fabrication`` and ``ocr_confidence``,
    on failures as much as on successes."""
    result = extract(1, IMAGE, ocr(), 35.0, cassette(tmp_path, OCR_TEXT)).result
    assert result.route is Route.VISION
    assert result.fabrication is not None
    assert result.ocr_confidence is not None


def test_a_disabled_page_is_not_recorded_as_having_taken_the_vision_route() -> None:
    """It never reached the stage. METADATA_SCHEMA.md defines ``route`` as the *final*
    route, so claiming ``vision`` would assert a stage ran that did not — and would oblige
    the sidecar to name a model that never saw the page.

    No ``fabrication`` either: there was no transcription to measure against, and zeros
    would read as measurements rather than as absence.
    """
    result = vision_disabled(2, 30.0)
    assert result.route is Route.OCR
    assert result.fabrication is None
    assert result.ocr_confidence == 30.0
    assert result.failure_reason is ReasonCode.VISION_DISABLED


def test_signals_are_computed_from_the_stripped_transcription(tmp_path: Path) -> None:
    """The LEGIBILITY line would otherwise inflate the word count and skew length_ratio."""
    client = cassette(tmp_path, f"{OCR_TEXT}\n\nLEGIBILITY: full")
    outcome = extract(31, IMAGE, ocr(), 35.0, client)
    assert "LEGIBILITY" not in outcome.result.markdown_fragment
    assert outcome.result.fabrication is not None
    assert outcome.result.fabrication.ocr_vision_agreement == 1.0


def test_compute_returns_all_three_signals() -> None:
    result = compute(OCR_TEXT, f"{OCR_TEXT} {ILLEGIBLE}")
    assert result.ocr_vision_agreement == 1.0
    assert result.length_ratio == 1.0
    assert result.illegible_marks == 1
