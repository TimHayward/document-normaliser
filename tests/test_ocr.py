"""WP07: OCR confidence arithmetic and the §5 acceptance bands.

Everything here runs without Tesseract installed. That is the point of the ``OcrEngine``
seam: the engine is a subprocess that may be absent, but the decision it feeds is where
D3's cost and correctness live and must be testable regardless. The handful of tests that
genuinely need the binary skip when it is missing.
"""

from __future__ import annotations

import pytest

from pdfepub2md.extract.ocr import (
    DEFAULT_OCR_THRESHOLDS,
    LOW_WORD_CONFIDENCE,
    RENDER_DPI,
    OcrMetrics,
    OcrResult,
    OcrThresholds,
    OcrVerdict,
    OcrWord,
    assess,
    low_fraction,
    page_confidence,
)
from pdfepub2md.extract.tesseract import TesseractEngine, available, parse_tsv
from pdfepub2md.pipeline import DeterministicError

TSV_HEADER = (
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num"
    "\tleft\ttop\twidth\theight\tconf\ttext"
)


def row(conf: str, text: str, level: str = "5") -> str:
    return f"{level}\t1\t1\t1\t1\t1\t0\t0\t10\t10\t{conf}\t{text}"


def result(*confidences: float) -> OcrResult:
    return OcrResult(
        words=tuple(OcrWord(text=f"w{i}", confidence=c) for i, c in enumerate(confidences))
    )


# --- parsing --------------------------------------------------------------------------


def test_structural_rows_are_dropped() -> None:
    """Tesseract emits a row per detected element — page, block, paragraph, line — each
    with conf -1 and no text. Including them would drag every page's mean towards nonsense
    in proportion to how many blocks it happens to have."""
    tsv = "\n".join(
        [TSV_HEADER, row("-1", "", level="1"), row("-1", "", level="4"), row("91", "ledger")]
    )
    parsed = parse_tsv(tsv)
    assert [word.text for word in parsed.words] == ["ledger"]
    assert parsed.words[0].confidence == 91.0


def test_blank_text_rows_are_dropped() -> None:
    tsv = "\n".join([TSV_HEADER, row("88", "  "), row("91", "ledger")])
    assert [word.text for word in parse_tsv(tsv).words] == ["ledger"]


def test_text_joins_the_recognised_words() -> None:
    tsv = "\n".join([TSV_HEADER, row("91", "the"), row("88", "ledger")])
    assert parse_tsv(tsv).text == "the ledger"


def test_unparseable_output_is_deterministic() -> None:
    """The same bytes will not parse differently next time, so retrying is pointless."""
    with pytest.raises(DeterministicError):
        parse_tsv("not a tsv at all")


def test_an_empty_page_is_recognised_as_empty() -> None:
    assert parse_tsv(TSV_HEADER).is_empty


# --- arithmetic -----------------------------------------------------------------------


def test_page_confidence_is_the_mean_of_scored_words() -> None:
    assert page_confidence(result(90.0, 80.0, 70.0)) == 80.0


def test_sentinel_rows_are_excluded_from_the_mean() -> None:
    """A -1 means "this row is not a word", not "this word scored zero"."""
    assert page_confidence(result(90.0, -1.0, 70.0)) == 80.0


def test_low_fraction_counts_words_under_sixty() -> None:
    assert low_fraction(result(90.0, 50.0, 90.0, 50.0)) == 0.5


def test_low_fraction_boundary_is_exclusive() -> None:
    """§5 says "conf < 60", so 60 itself is not a low-confidence word."""
    assert low_fraction(result(float(LOW_WORD_CONFIDENCE))) == 0.0
    assert low_fraction(result(float(LOW_WORD_CONFIDENCE - 1))) == 1.0


def test_no_scored_words_yields_zero_rather_than_dividing() -> None:
    assert page_confidence(result()) == 0.0
    assert low_fraction(result()) == 0.0


# --- the acceptance bands -------------------------------------------------------------

#: A page that is unambiguously a scan. Every band below is decided by the confidence
#: figures alone; `image_coverage` changes nothing unless no words came back at all, which
#: the two empty-result tests cover.
SCAN = 1.0


def banded(words: OcrResult, thresholds: OcrThresholds = DEFAULT_OCR_THRESHOLDS) -> OcrMetrics:
    return assess(words, thresholds, image_coverage=SCAN)


def test_a_clean_scan_is_accepted() -> None:
    """§5: page_conf >= 85 and low_frac <= 0.10."""
    assert banded(result(*[90.0] * 10)).verdict is OcrVerdict.ACCEPT


def test_a_middling_scan_is_flagged_without_escalating() -> None:
    """§5's middle band, and the one worth noticing: a page can be marked doubtful without
    costing anything. Escalation is the only branch that spends money."""
    assert banded(result(*[75.0] * 10)).verdict is OcrVerdict.FLAG


def test_a_poor_scan_escalates() -> None:
    """§5: page_conf < 70."""
    assert banded(result(*[50.0] * 10)).verdict is OcrVerdict.ESCALATE


def test_high_mean_with_concentrated_low_confidence_escalates() -> None:
    """§5's second escalation clause. A page whose mean is respectable can still be mostly
    guesswork concentrated in a few regions, which is what low_frac exists to catch.

    This is the ordering trap: testing the flag band before the escalate clause would
    strand this page at ``low_confidence`` and silently suppress the escalation §5 asks for.
    """
    # Mean 76 — inside the flag band — but a third of the words are near-illegible.
    metrics = banded(result(*([100.0] * 7 + [20.0] * 3)))
    assert metrics.low_frac > DEFAULT_OCR_THRESHOLDS.escalate_low_frac
    assert metrics.verdict is OcrVerdict.ESCALATE


def test_acceptance_requires_both_conditions() -> None:
    """A high mean is not enough on its own.

    Mean 91 clears the acceptance bar comfortably, but 15% of the words are weak — over
    the 10% acceptance limit and under the 25% escalation limit. The page is flagged: kept,
    marked doubtful, and costing nothing.
    """
    metrics = banded(result(*([100.0] * 17 + [40.0] * 3)))
    assert metrics.page_conf >= DEFAULT_OCR_THRESHOLDS.accept_confidence
    assert metrics.low_frac > DEFAULT_OCR_THRESHOLDS.accept_low_frac
    assert metrics.low_frac <= DEFAULT_OCR_THRESHOLDS.escalate_low_frac
    assert metrics.verdict is OcrVerdict.FLAG


def test_a_page_with_no_ink_and_no_words_is_blank() -> None:
    """§5: a blank page emits its anchor only, at status ok. Not a failure, and not
    something to escalate — there is nothing on the page to read."""
    assert assess(OcrResult(words=()), image_coverage=0.0).verdict is OcrVerdict.EMPTY


def test_a_page_covered_in_ink_that_reads_nothing_escalates() -> None:
    """RISKS.md R13, at the level of the arithmetic.

    The same empty OcrResult, and the opposite verdict, decided entirely by how much ink is
    on the page. Tesseract cannot tell "blank" from "illegible" — it returns nothing either
    way — so reading its silence as emptiness discarded whole pages at status ``ok``.
    """
    assert assess(OcrResult(words=()), image_coverage=0.99).verdict is OcrVerdict.ESCALATE


def test_the_blank_boundary_is_a_threshold_not_a_test_for_zero() -> None:
    """A page bearing nothing but a logo is still blank. §4 treats images under 1% of page
    area as decorative, so the 10% bar sits well clear of that and well clear of the
    ~99% coverage of a full-page scan."""
    assert assess(OcrResult(words=()), image_coverage=0.05).verdict is OcrVerdict.EMPTY
    assert assess(OcrResult(words=()), image_coverage=0.10).verdict is OcrVerdict.ESCALATE


def test_thresholds_are_injectable_for_the_sweep() -> None:
    """TEST_STRATEGY.md §4 calibrates these; the sweep must be able to vary them."""
    lenient = OcrThresholds(accept_confidence=70.0)
    assert banded(result(*[75.0] * 10)).verdict is OcrVerdict.FLAG
    assert banded(result(*[75.0] * 10), lenient).verdict is OcrVerdict.ACCEPT


def test_the_render_resolution_matches_the_specification() -> None:
    assert RENDER_DPI == 300


# --- the engine, when it is installed -------------------------------------------------

needs_tesseract = pytest.mark.skipif(
    not available(), reason="Tesseract is not installed (ARCHITECTURE.md §5 prerequisite)"
)


def test_a_missing_binary_fails_at_construction() -> None:
    """Rather than partway through someone's book."""
    from pdfepub2md.extract.tesseract import TesseractUnavailable

    with pytest.raises(TesseractUnavailable):
        TesseractEngine(binary="definitely-not-a-real-binary-name")


@needs_tesseract
def test_the_engine_reports_a_real_version() -> None:
    """TEST_STRATEGY.md §4 makes a Tesseract version change a recalibration trigger, so the
    sidecar must carry the version that actually ran."""
    engine = TesseractEngine()
    assert engine.tool_version.startswith("tesseract ")
    assert engine.tool_version != "tesseract unknown"


@needs_tesseract
def test_the_engine_reads_a_rendered_page(reader, f01_path) -> None:
    """F06's shape: a page rendered from a born-digital PDF should read back cleanly."""
    doc = reader.open(f01_path)
    try:
        image = reader.render_png(doc, 1, dpi=RENDER_DPI)
    finally:
        reader.close(doc)

    metrics = banded(TesseractEngine().recognise(image))
    assert metrics.word_count > 20
    assert metrics.verdict is OcrVerdict.ACCEPT
