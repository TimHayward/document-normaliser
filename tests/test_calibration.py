"""TEST_STRATEGY.md §4 — the threshold calibration, and the gate that keeps it honest.

§4 is explicit that "this method, not the initial values, is the contract". Every threshold
in PIPELINE.md §3, §5 and §6 is marked ASSUMPTION, and this module is what turns the method
into something CI can enforce:

- the record format round-trips, so a sweep replays exactly what was recorded;
- the sweep is a *replay* and never reprocesses, which is what makes 72 candidates affordable;
- the committed record set still elects the shipped operating point.

That last one is the gate. Changing a threshold in `OcrThresholds` without re-running the
sweep now fails here, which is the closest a test can come to enforcing "the framework
documents are the specification".
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pdfepub2md.calibration import (
    CalibrationRecord,
    best,
    grid,
    read_records,
    shipped,
    sweep,
    table,
    versions_in,
    write_records,
)
from pdfepub2md.calibration.sweep import (
    FABRICATION_WER,
    Candidate,
    evaluate,
    judgeable,
    scores_escalation,
    word_error_rate,
)
from pdfepub2md.extract.ocr import OcrThresholds
from pdfepub2md.schemas import PageSignals

RECORDS = Path(__file__).parent / "fixtures" / "calibration.ndjson"


@pytest.fixture(scope="module")
def records() -> list[CalibrationRecord]:
    return read_records(RECORDS)


# --- word error rate ------------------------------------------------------------------


def test_identical_text_scores_zero() -> None:
    assert word_error_rate("the apparatus records", "the apparatus records") == 0.0


def test_error_rate_is_relative_to_the_reference_length() -> None:
    """One substitution in four words is 0.25, whatever the hypothesis length."""
    assert word_error_rate("a b c d", "a b c X") == 0.25


def test_a_transcription_that_read_nothing_scores_one() -> None:
    assert word_error_rate("a b c d", "") == 1.0


def test_an_empty_reference_is_not_a_division() -> None:
    assert word_error_rate("", "") == 0.0
    assert word_error_rate("", "invented text") == 1.0


def test_case_and_punctuation_are_not_errors() -> None:
    """The measure is of words read, not of typography — the contract's own normalisation
    would remove these differences before anything consumed the text."""
    assert word_error_rate("The Apparatus, records.", "the apparatus records") == 0.0


# --- the record format ----------------------------------------------------------------


def test_a_record_round_trips_through_ndjson(tmp_path: Path) -> None:
    """A sweep replays from records, so anything lost in the round trip is a decision input
    the sweep would silently stop seeing."""
    original = CalibrationRecord(
        source="F07",
        page=3,
        signals=PageSignals(
            chars=0, replacement_ratio=0.0, lexicon_hit_rate=0.0, image_coverage=0.99
        ),
        ocr_words=(("apparatus", 91.5), ("records", 44.0)),
        ground_truth="apparatus records",
        vision_text="the apparatus records",
        tool_versions={"tesseract": "5.5.3"},
    )
    path = write_records(tmp_path / "records.ndjson", [original])
    assert read_records(path) == [original]


def test_ocr_words_rebuild_the_engine_result(records: list[CalibrationRecord]) -> None:
    """`assess` takes an OcrResult, so a record has to be able to produce one."""
    record = next(r for r in records if r.ocr_words)
    result = record.as_ocr_result()
    assert len(result.words) == len(record.ocr_words)
    assert result.text == record.ocr_text


def test_every_record_names_the_engine_that_produced_it(
    records: list[CalibrationRecord],
) -> None:
    """§4's recalibration trigger: "any Tesseract, PyMuPDF or vision model version change
    reruns the sweep". A record that does not say which engine read it cannot tell you
    whether a sweep is still valid."""
    assert all(record.tool_versions for record in records)
    tools = {tool for version in versions_in(records) for tool in [version.split("=")[0]]}
    assert tools == {"tesseract", "pymupdf"}


def test_one_engine_version_across_the_set(records: list[CalibrationRecord]) -> None:
    """Two Tesseract versions in one set means the sweep is comparing decisions taken by
    different engines, and its conclusions describe neither of them."""
    versions = versions_in(records)
    assert len({v for v in versions if v.startswith("tesseract=")}) == 1


# --- the sweep ------------------------------------------------------------------------


def test_the_grid_never_puts_the_escalation_bar_above_the_acceptance_bar() -> None:
    """A `flag_confidence` above `accept_confidence` is not a band, it is a contradiction:
    a page could clear acceptance and still be escalated."""
    assert all(c.ocr.flag_confidence < c.ocr.accept_confidence for c in grid())


def test_the_sweep_replays_without_an_engine(records: list[CalibrationRecord]) -> None:
    """§4 step 2: "no reprocessing needed; the sidecar carries all inputs to the decision".

    Nothing here has Tesseract available and nothing needs it — which is exactly why 72
    candidates can be evaluated exhaustively rather than sampled.
    """
    outcomes = sweep(records, grid())
    assert len(outcomes) == len(grid())
    assert all(outcome.pages == len(records) for outcome in outcomes)


def test_a_stricter_acceptance_bar_never_accepts_more(
    records: list[CalibrationRecord],
) -> None:
    """The one monotonicity the bands must have. Without it the sweep's table cannot be
    read as a trade-off at all."""
    lenient = evaluate(records, Candidate(ocr=OcrThresholds(accept_confidence=80.0)))
    strict = evaluate(records, Candidate(ocr=OcrThresholds(accept_confidence=95.0)))
    assert strict.accepted <= lenient.accepted


def test_loosening_the_low_fraction_limit_admits_a_fabrication(
    records: list[CalibrationRecord],
) -> None:
    """The single boundary this corpus genuinely discriminates, and it argues for the
    shipped value.

    One recorded page reads 15 words of ~142 at confidence 85.9 and `low_frac` 0.133 — a WER
    of 0.93 against ground truth. At the shipped `accept_low_frac` of 0.10 it is flagged; at
    0.20 it reaches `ok`, and the sweep counts it as a fabricated-word acceptance, which is
    the quantity §4 exists to minimise. (It is also R12 in miniature: the page's confidence
    figures look respectable because they describe only the tenth of the page that was read.)
    """
    shipped_point = evaluate(records, Candidate(ocr=OcrThresholds(accept_low_frac=0.10)))
    loosened = evaluate(records, Candidate(ocr=OcrThresholds(accept_low_frac=0.20)))

    assert shipped_point.fabrications_accepted == 0
    assert loosened.fabrications_accepted > shipped_point.fabrications_accepted


def test_an_unreadable_page_is_never_counted_as_correct(
    records: list[CalibrationRecord],
) -> None:
    """RISKS.md R13, at the level of the metric.

    The pages that recognised nothing at all score a WER of 1.0, and the sweep must count
    them. The first version skipped every `empty` verdict, which excluded precisely the
    worst pages in the corpus and gave all 72 candidates an identical, flattering error rate.
    """
    destroyed = [r for r in records if not r.ocr_words and r.ground_truth]
    assert destroyed, "the corpus no longer contains a page that reads nothing"

    outcome = evaluate(records, shipped())
    assert outcome.scored >= len(destroyed)
    assert outcome.mean_wer > 0.0


# --- the gate -------------------------------------------------------------------------


def test_the_committed_records_still_elect_the_shipped_operating_point(
    records: list[CalibrationRecord],
) -> None:
    """§4's contract, enforced.

    PIPELINE.md §5's values are ASSUMPTION operating points, and this is what stops them
    from being changed on taste. Editing `OcrThresholds` without re-recording and re-running
    the sweep fails here.

    If this fails after a deliberate change, the fix is not to update the expectation: it is
    to run `scripts/calibrate.py`, look at the table, and change PIPELINE.md §5 in the same
    commit as the code — or to leave the threshold alone.
    """
    pool = judgeable(grid(), escalation_scored=scores_escalation(records))
    chosen = best(sweep(records, pool))

    assert chosen is not None
    assert chosen.candidate == shipped(), (
        f"the sweep now prefers {chosen.candidate.describe()} over the shipped "
        f"{shipped().describe()}; re-run scripts/calibrate.py and update PIPELINE.md §5"
    )


def test_the_shipped_point_accepts_no_fabrications(records: list[CalibrationRecord]) -> None:
    """§4's objective, stated as a number: no page reaches `ok` whose transcription
    disagrees badly with what the page says."""
    outcome = evaluate(records, shipped())
    assert outcome.fabrications_accepted == 0
    assert outcome.scored > 0, "a sweep that scored nothing proves nothing"


def test_candidates_the_corpus_cannot_judge_are_excluded_from_the_recommendation() -> None:
    """Without a recorded vision response, an escalated page contributes its OCR text just
    as a flagged one would. Escalating therefore looks like pure cost — its saving measured,
    its benefit invisible — and an unguarded sweep would recommend escalating less on the
    strength of evidence it does not have. Stricter candidates stay; looser ones go.
    """
    pool = judgeable(grid(), escalation_scored=False)
    reference = shipped().ocr

    assert pool, "the shipped point itself must survive the filter"
    assert all(c.ocr.escalate_low_frac <= reference.escalate_low_frac for c in pool)
    assert all(c.ocr.flag_confidence >= reference.flag_confidence for c in pool)
    assert shipped() in pool
    assert len(pool) < len(grid())


def test_the_filter_lifts_once_vision_responses_are_recorded() -> None:
    """The restriction is about missing evidence, not about a preference. Record the
    cassettes §6 needs and the whole grid becomes judgeable again."""
    assert judgeable(grid(), escalation_scored=True) == grid()


def test_a_tie_prefers_the_shipped_point_over_grid_order(
    records: list[CalibrationRecord],
) -> None:
    """A corpus that cannot separate two candidates is not an argument for changing one.

    The first sweep run tied on every real metric and `min` returned whichever vector the
    grid emitted first — which happened to be a *looser* acceptance bar than shipped. A
    recommendation has to come from evidence, so ties resolve towards standing still.
    """
    outcomes = sweep(records, judgeable(grid(), escalation_scored=False))
    chosen = best(outcomes)
    assert chosen is not None

    tied = [
        outcome
        for outcome in outcomes
        if (outcome.fabrication_rate, outcome.escalation_rate, round(outcome.mean_wer, 9))
        == (chosen.fabrication_rate, chosen.escalation_rate, round(chosen.mean_wer, 9))
    ]
    assert len(tied) > 1, "no tie to break; this test is no longer exercising anything"
    assert chosen.candidate == shipped()


def test_an_escalation_budget_excludes_rather_than_penalises(
    records: list[CalibrationRecord],
) -> None:
    """§4 makes the escalation rate a constraint reported alongside the objective, not a
    term summed into it. A budget nothing can meet returns nothing, rather than quietly
    returning the least-bad overspend."""
    assert best(sweep(records, grid()), max_escalation_rate=0.0) is None


# --- the published table --------------------------------------------------------------


def test_the_table_has_a_row_per_candidate(records: list[CalibrationRecord]) -> None:
    """§4 step 3: "publish the chosen operating point and the full sweep table with the
    release". Full means full — a truncated table hides the trade it exists to show."""
    outcomes = sweep(records, grid())
    lines = table(outcomes).splitlines()
    assert len(lines) == len(outcomes) + 2  # header and rule


def test_the_published_table_matches_the_committed_records() -> None:
    """docs/calibration/sweep.txt is the released artefact. It is regenerated by
    `uv run python scripts/calibrate.py sweep tests/fixtures/calibration.ndjson`, and it
    going stale would publish a calibration the code no longer performs."""
    published = (Path(__file__).parents[1] / "docs" / "calibration" / "sweep.txt").read_text(
        encoding="utf-8"
    )
    outcomes = sweep(read_records(RECORDS), grid())
    assert table(outcomes) in published
    assert shipped().describe() in published


def test_the_fabrication_bar_is_stated_rather_than_implied() -> None:
    """A WER over 0.5 means most of the words are wrong. The threshold is arbitrary in the
    way any line must be, so it is named and importable rather than buried in a comparison."""
    assert 0.0 < FABRICATION_WER < 1.0
