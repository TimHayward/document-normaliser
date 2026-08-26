"""TEST_STRATEGY.md §3 layer 2 — the metric envelope for the stochastic routes.

The scanned fixtures cannot be golden-diffed: OCR output moves with the engine version, and
a byte comparison would fail on every Tesseract upgrade while saying nothing about whether
the upgrade was good. §3's answer is an envelope — three one-sided rules against numbers
measured into `baseline.json` — and this module applies them.

Re-establish after any Tesseract or PyMuPDF change (§4's recalibration trigger):

    uv run python scripts/baseline.py --update

Marked `slow` throughout: every test here runs real OCR over a 300 dpi page. The rule tests
at the bottom are not, because they exercise the comparison rather than the pipeline, and
those are the ones that would catch the envelope silently passing everything.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from pdfepub2md.calibration import (
    STATUS_ORDER,
    TOKEN_TOLERANCE,
    WER_TOLERANCE,
    Measurement,
    compare,
    read_baseline,
)
from pdfepub2md.extract.tesseract import available
from pdfepub2md.schemas import PageStatus
from tests.metrics import FIXTURES, measure

BASELINE = Path(__file__).parent / "baseline.json"

needs_tesseract = pytest.mark.skipif(not available(), reason="Tesseract is not installed")


@pytest.fixture(scope="module")
def recorded() -> dict[str, Measurement]:
    if not BASELINE.exists():
        pytest.skip("no baseline; establish one with scripts/baseline.py --update")
    return read_baseline(BASELINE)


# --- the envelope itself --------------------------------------------------------------


@pytest.mark.slow
@needs_tesseract
@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_the_fixture_stays_within_its_envelope(
    name: str, recorded: dict[str, Measurement], tmp_path: Path
) -> None:
    """§3's three rules, against the committed numbers.

    A failure here does not mean the code is wrong — it means output changed for the worse
    against a recorded measurement. Read which rule fired: a word-error-rate regression is
    an extraction change, a status regression is a routing or acceptance change, and a token
    drift is a change in what a consuming model is billed for.
    """
    assert name in recorded, f"{name} is not in the baseline; run scripts/baseline.py --update"

    regressions = compare(recorded[name], measure(name, tmp_path))
    assert regressions == [], "\n".join(str(regression) for regression in regressions)


def test_the_baseline_covers_every_fixture_the_harness_measures(
    recorded: dict[str, Measurement],
) -> None:
    """A fixture that fell out of the baseline would be silently unmeasured — the envelope
    would keep passing while covering less."""
    assert set(recorded) == set(FIXTURES)


def test_the_baseline_records_which_engine_produced_it(
    recorded: dict[str, Measurement],
) -> None:
    """§4's recalibration trigger keys on tool versions. Numbers that do not say which
    Tesseract produced them cannot say whether they are still the right numbers."""
    for name, measurement in recorded.items():
        assert measurement.tool_versions.get("tesseract"), f"{name} has no engine recorded"
        assert measurement.tool_versions.get("pymupdf"), f"{name} has no reader recorded"


@pytest.mark.slow
@needs_tesseract
def test_the_recorded_engine_is_the_one_running_now(
    recorded: dict[str, Measurement], tmp_path: Path
) -> None:
    """Not a failure so much as a warning that the comparison has stopped being a
    comparison: against a different Tesseract the envelope measures the upgrade."""
    current = measure("F06", tmp_path)
    assert current.tool_versions == recorded["F06"].tool_versions, (
        "the baseline was recorded with different tool versions; re-establish it with "
        "scripts/baseline.py --update and review the diff as an engine change, not a "
        "code change"
    )


# --- the rules, without the pipeline --------------------------------------------------

SAMPLE = Measurement(
    fixture="X",
    word_error_rate=0.20,
    statuses=("ok", "low_confidence"),
    agreements=(),
    token_count=1000,
    token_count_method="local_bytes_div_4",
)


def test_an_identical_measurement_is_within_the_envelope() -> None:
    assert compare(SAMPLE, SAMPLE) == []


def test_word_error_rate_may_worsen_within_the_tolerance_but_not_past_it() -> None:
    """§3: "may not worsen by more than 10 per cent relative"."""
    inside = replace(SAMPLE, word_error_rate=0.20 * (1 + WER_TOLERANCE))
    outside = replace(SAMPLE, word_error_rate=0.20 * (1 + WER_TOLERANCE) + 0.001)

    assert compare(SAMPLE, inside) == []
    assert [r.rule for r in compare(SAMPLE, outside)] == ["word error rate"]


def test_a_better_word_error_rate_is_never_a_regression() -> None:
    """The envelope is one-sided. Improvement passes, and shows up when the baseline is
    next re-established."""
    assert compare(SAMPLE, replace(SAMPLE, word_error_rate=0.0)) == []


def test_a_perfect_baseline_admits_no_worsening_at_all() -> None:
    """A relative tolerance on zero is zero, and that is the right reading: a fixture that
    used to read perfectly and no longer does has regressed by any measure."""
    perfect = replace(SAMPLE, word_error_rate=0.0)
    assert compare(perfect, perfect) == []
    assert [r.rule for r in compare(perfect, replace(perfect, word_error_rate=0.001))] == [
        "word error rate"
    ]


def test_a_page_may_improve_its_status_but_never_worsen_it() -> None:
    """§3's ordering: ok > low_confidence > suspect > failed."""
    improved = replace(SAMPLE, statuses=("ok", "ok"))
    worsened = replace(SAMPLE, statuses=("low_confidence", "low_confidence"))

    assert compare(SAMPLE, improved) == []
    assert [r.rule for r in compare(SAMPLE, worsened)] == ["page status"]


@pytest.mark.parametrize("status", [s for s in STATUS_ORDER if s is not PageStatus.OK])
def test_every_step_down_the_ordering_is_caught(status: PageStatus) -> None:
    """Each rank below `ok` must register, not only the extremes."""
    baseline = replace(SAMPLE, statuses=("ok",))
    current = replace(SAMPLE, statuses=(status.value,))
    assert [r.rule for r in compare(baseline, current)] == ["page status"]


def test_a_status_rule_reports_the_page_that_moved() -> None:
    """The message is the debugging surface: "something regressed" over a 400-page book is
    not a finding."""
    baseline = replace(SAMPLE, statuses=("ok", "ok", "ok"))
    current = replace(SAMPLE, statuses=("ok", "ok", "failed"))
    (regression,) = compare(baseline, current)
    assert "page 3" in regression.detail
    assert "failed" in regression.detail


def test_one_page_improving_never_offsets_another_getting_worse() -> None:
    """Why statuses are kept per page rather than as a histogram. These two measurements
    have the identical distribution and the second is plainly worse."""
    baseline = replace(SAMPLE, statuses=("ok", "failed"))
    current = replace(SAMPLE, statuses=("failed", "ok"))
    assert [r.rule for r in compare(baseline, current)] == ["page status"]


def test_token_count_may_drift_either_way_within_the_tolerance() -> None:
    """§3: "may not drift more than 5 per cent ... without an accompanying contract version
    bump". Drift, not worsening — the count is what a consuming model is billed for, so a
    large swing is a change in the product even when the text is arguably better."""
    for factor in (1 + TOKEN_TOLERANCE, 1 - TOKEN_TOLERANCE):
        assert compare(SAMPLE, replace(SAMPLE, token_count=int(1000 * factor))) == []

    for count in (1000 + int(1000 * TOKEN_TOLERANCE) + 10, 1000 - int(1000 * TOKEN_TOLERANCE) - 10):
        rules = [r.rule for r in compare(SAMPLE, replace(SAMPLE, token_count=count))]
        assert rules == ["token count"], f"{count} tokens should have registered as drift"


def test_a_lost_page_is_reported_as_a_page_count_change() -> None:
    """Not a status regression — there is no status to compare — but the most serious thing
    the envelope can see, so it must not fall through the per-page loop silently."""
    (regression,) = compare(SAMPLE, replace(SAMPLE, statuses=("ok",)))
    assert regression.rule == "page count"


def test_every_violated_rule_is_reported_not_just_the_first() -> None:
    """A run that regressed on three counts should say so once, rather than three times
    across three fix-and-rerun cycles."""
    worse = replace(SAMPLE, word_error_rate=0.9, statuses=("failed", "failed"), token_count=1)
    assert {r.rule for r in compare(SAMPLE, worse)} == {
        "word error rate",
        "page status",
        "token count",
    }
