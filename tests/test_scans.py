"""F06 to F09 against a real Tesseract (TEST_STRATEGY.md §1).

These are the fixtures that need the engine. They skip when it is absent, but everything
here is the point of WP07: a scan that reads cleanly is accepted, a scan that does not
escalates, and a page's route is decided per page rather than per document.

The numbers are asserted as *bands*, not as recorded values. §3 keeps measured figures in a
committed baseline rather than in assertions, precisely so a test does not have to be edited
every time a Tesseract release moves a confidence by a point.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pdfepub2md.contract import check_document
from pdfepub2md.convert import convert_pdf
from pdfepub2md.extract.ocr import RENDER_DPI, OcrVerdict, assess
from pdfepub2md.extract.tesseract import TesseractEngine, available
from pdfepub2md.pdf.inventory import inventory_for_path
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.schemas import PageStatus, Route, RouteChoice
from pdfepub2md.store import Storage
from tests.fixtures.gen.pdfs import PdfFixture, mis_map
from tests.fixtures.gen.scans import (
    F07_DEGRADATION,
    MILD_DEGRADATION,
    RECALL_COLLAPSE,
    Degradation,
    f06_clean_scan,
    f07_degraded_scan,
    f08_photographed_insert,
    f09_mixed_document,
    f10b_mis_decoded_over_scan,
)

#: Skipped without the engine, and marked ``slow`` because they are: each test rasterises
#: 300 dpi pages and runs real OCR over them, so this file alone takes minutes while the
#: rest of the suite takes seconds. Run ``pytest -m "not slow"`` to skip them during a tight
#: edit loop; they stay in the default run because they are the only tests that exercise
#: WP07 against a real engine rather than a stub.
pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(
        not available(), reason="Tesseract is not installed (ARCHITECTURE.md §5 prerequisite)"
    ),
]


@pytest.fixture(scope="module")
def engine() -> TesseractEngine:
    return TesseractEngine()


def write(tmp_path: Path, fixture: PdfFixture) -> Path:
    path = tmp_path / f"{fixture.identifier}.pdf"
    path.write_bytes(fixture.data)
    return path


def word_error_rate(truth: str, actual: str) -> float:
    """Word error rate: edit distance over the reference length.

    §1 measures F06 against ground truth this way. Case and punctuation are normalised away
    because neither is what OCR is being judged on here — a lost comma is not a misread page.
    """
    import re

    def words(text: str) -> list[str]:
        return re.findall(r"[a-z0-9]+", text.lower())

    reference, hypothesis = words(truth), words(actual)
    if not reference:
        return 0.0

    previous = list(range(len(hypothesis) + 1))
    for index, left in enumerate(reference, start=1):
        current = [index]
        for offset, right in enumerate(hypothesis, start=1):
            current.append(
                min(previous[offset] + 1, current[offset - 1] + 1,
                    previous[offset - 1] + (left != right))
            )
        previous = current
    return previous[-1] / len(reference)


def ocr_page(reader: PyMuPdfReader, engine: TesseractEngine, path: Path, page: int):
    """Render and recognise one page, returning its metrics and the raw result.

    Recognition runs once. Calling it twice — once for the metrics, once for the text —
    doubles the slowest step in the suite for no gain, and these fixtures OCR full 300 dpi
    pages.
    """
    doc = reader.open(path)
    try:
        image = reader.render_png(doc, page, dpi=RENDER_DPI)
    finally:
        reader.close(doc)
    result = engine.recognise(image)
    # These are all image-only scans, so the page is covered in ink by construction. The
    # figure only changes the verdict when nothing at all was recognised (RISKS.md R13),
    # and here that means "unreadable", never "blank".
    return assess(result, image_coverage=1.0), result


# --- F06: a clean scan ------------------------------------------------------------


def test_f06_routes_every_page_to_ocr(reader: PyMuPdfReader, tmp_path: Path) -> None:
    """F06: "All pages route ``ocr``". The re-embedded image carries no text layer, so
    rule 1 fires — there is nothing for the text-layer route to read."""
    inventory = inventory_for_path(reader, write(tmp_path, f06_clean_scan()))
    assert [d.route for d in inventory.routes] == [RouteChoice.OCR] * 2
    assert {d.rule_fired for d in inventory.routes} == {1}


def test_f06_is_accepted_without_escalating(
    reader: PyMuPdfReader, engine: TesseractEngine, tmp_path: Path
) -> None:
    """F06: "status ``ok``". A clean 300 dpi scan is what §5's acceptance band is for, and
    escalating it would spend money on a page OCR read perfectly well."""
    metrics, _ = ocr_page(reader, engine, write(tmp_path, f06_clean_scan()), 1)
    assert metrics.verdict is OcrVerdict.ACCEPT
    assert metrics.page_conf > 85.0
    assert metrics.low_frac <= 0.10


def test_f06_reads_back_close_to_ground_truth(
    reader: PyMuPdfReader, engine: TesseractEngine, tmp_path: Path
) -> None:
    """F06's word error rate assertion.

    Ground truth is exact by construction: the page image was rasterised from a document we
    generated, so what it *says* is known rather than transcribed by hand.
    """
    fixture = f06_clean_scan()
    _, result = ocr_page(reader, engine, write(tmp_path, fixture), 1)
    rate = word_error_rate(" ".join(fixture.pages[0]), result.text)
    assert rate < 0.10, f"word error rate {rate:.3f} on a clean scan"


def test_f06_converts_end_to_end(
    reader: PyMuPdfReader, engine: TesseractEngine, storage: Storage, tmp_path: Path
) -> None:
    result = convert_pdf(reader, storage, write(tmp_path, f06_clean_scan()), ocr_engine=engine)
    assert {page.route for page in result.results} == {Route.OCR}
    assert {page.status for page in result.results} == {PageStatus.OK}
    assert check_document(result.document.markdown) == []


def test_f06_output_carries_the_page_text(
    reader: PyMuPdfReader, engine: TesseractEngine, storage: Storage, tmp_path: Path
) -> None:
    fixture = f06_clean_scan()
    result = convert_pdf(reader, storage, write(tmp_path, fixture), ocr_engine=engine)
    rate = word_error_rate(
        " ".join(fixture.paragraphs()), result.document.markdown.split("---", 2)[2]
    )
    assert rate < 0.15


# --- F07: a degraded scan ---------------------------------------------------------


def test_f07_escalates_rather_than_being_accepted(
    reader: PyMuPdfReader, engine: TesseractEngine, tmp_path: Path
) -> None:
    """F07: "Pages escalate to vision". This is the fixture that proves the escalation
    branch is reachable from real degradation rather than only from a stubbed engine."""
    metrics, _ = ocr_page(reader, engine, write(tmp_path, f07_degraded_scan()), 1)
    assert metrics.verdict is OcrVerdict.ESCALATE
    assert metrics.page_conf < 70.0


def test_f07_lands_where_the_fabrication_signature_can_fire(
    reader: PyMuPdfReader, engine: TesseractEngine, tmp_path: Path
) -> None:
    """§6's suspect rule needs ``page_conf < 40``.

    A fixture that escalated at confidence 65 would exercise the escalation but never the
    fabrication check, leaving D3's whole purpose untested against real input.
    """
    metrics, _ = ocr_page(reader, engine, write(tmp_path, f07_degraded_scan()), 1)
    assert metrics.page_conf < 40.0


def test_f07_without_vision_fails_the_pages_visibly(
    reader: PyMuPdfReader, engine: TesseractEngine, storage: Storage, tmp_path: Path
) -> None:
    """ARCHITECTURE.md §8's zero-egress mode on a file that genuinely needs vision. The
    cost of the choice is named per page rather than absorbed."""
    from pdfepub2md.schemas import JobFlags, ReasonCode

    result = convert_pdf(
        reader, storage, write(tmp_path, f07_degraded_scan()),
        flags=JobFlags(allow_vision=False), ocr_engine=engine,
    )
    assert {page.failure_reason for page in result.results} == {ReasonCode.VISION_DISABLED}
    assert "extraction failed (vision_disabled)" in result.document.markdown


def test_the_degradation_ladder_is_monotonic(
    reader: PyMuPdfReader, engine: TesseractEngine, tmp_path: Path
) -> None:
    """More degradation must not read *better*.

    The property the §4 sweep depends on: it varies these parameters looking for an
    operating point, and a non-monotonic knob would make that search meaningless.
    """
    scores = []
    for degradation in (Degradation(), MILD_DEGRADATION, F07_DEGRADATION):
        path = tmp_path / f"{degradation.blur}-{degradation.noise}.pdf"
        path.write_bytes(f07_degraded_scan(degradation).data)
        metrics, _ = ocr_page(reader, engine, path, 1)
        scores.append(metrics.page_conf)

    assert scores == sorted(scores, reverse=True), f"confidence not monotonic: {scores}"


def test_a_mild_degradation_is_still_accepted(
    reader: PyMuPdfReader, engine: TesseractEngine, tmp_path: Path
) -> None:
    """Pins the other side of the band. A rule that escalated everything slightly imperfect
    would be safe and ruinously expensive."""
    path = tmp_path / "mild.pdf"
    path.write_bytes(f07_degraded_scan(MILD_DEGRADATION).data)
    metrics, _ = ocr_page(reader, engine, path, 1)
    assert metrics.verdict is OcrVerdict.ACCEPT


# --- F08 and F09: routing is per page ----------------------------------------------


def test_f08_routes_only_the_photographed_page_away(
    reader: PyMuPdfReader, tmp_path: Path
) -> None:
    """F08: "Only the photo page routes away from ``text_layer``; other pages unaffected".

    The isolation-of-routing test. A document-level decision would pass every single-route
    fixture and fail here.
    """
    inventory = inventory_for_path(reader, write(tmp_path, f08_photographed_insert()))
    routes = [d.route for d in inventory.routes]
    assert routes == [RouteChoice.TEXT_LAYER, RouteChoice.TEXT_LAYER, RouteChoice.OCR]


def test_f09_uses_more_than_one_route_in_one_file(
    reader: PyMuPdfReader, tmp_path: Path
) -> None:
    """F09: "one file, three routes" — per-page routing is the design intent of §3."""
    inventory = inventory_for_path(reader, write(tmp_path, f09_mixed_document()))
    assert {d.route for d in inventory.routes} == {RouteChoice.TEXT_LAYER, RouteChoice.OCR}


def test_f09_converts_end_to_end(
    reader: PyMuPdfReader, engine: TesseractEngine, storage: Storage, tmp_path: Path
) -> None:
    """A single document carrying born-digital text, a clean scan and a degraded one."""
    from pdfepub2md.schemas import JobFlags

    result = convert_pdf(
        reader, storage, write(tmp_path, f09_mixed_document()),
        flags=JobFlags(allow_vision=False), ocr_engine=engine,
    )
    assert {page.route for page in result.results} == {Route.TEXT_LAYER, Route.OCR}
    assert check_document(result.document.markdown) == []


def test_a_mixed_document_writes_a_sidecar(
    reader: PyMuPdfReader, engine: TesseractEngine, storage: Storage, tmp_path: Path
) -> None:
    """PIPELINE.md §10 writes one automatically when any page is not ``ok``, and F09's
    degraded pages are exactly that case."""
    from pdfepub2md.schemas import JobFlags

    result = convert_pdf(
        reader, storage, write(tmp_path, f09_mixed_document()),
        flags=JobFlags(allow_vision=False), ocr_engine=engine,
    )
    assert result.sidecar_path is not None
    assert result.sidecar is not None
    routes = {page.route for page in result.sidecar.pages or []}
    assert routes == {Route.TEXT_LAYER, Route.OCR}


# --- R12: the recall gap in §5's bands ---------------------------------------------


def test_a_page_can_lose_most_of_its_text_and_still_be_flagged_rather_than_escalated(
    reader: PyMuPdfReader, engine: TesseractEngine, tmp_path: Path
) -> None:
    """RISKS.md R12, pinned as a fixture so the gap stays visible.

    §5 decides on ``page_conf`` and ``low_frac``, and **neither measures recall**. Both
    describe confidence in the words that *were* found; neither notices the words that were
    not. Tesseract reports high confidence on the handful of words it still recognises and
    simply omits the rest, so a page can lose most of its content and be accepted or merely
    flagged.

    Measured here: roughly a tenth of the words survive, confidence stays in the eighties,
    and the page does not escalate. The output would carry a fraction of the page under a
    "low confidence" note rather than the vision path or a failure.

    This test asserts the *current* behaviour, not the desired behaviour. If R12 is ever
    resolved by adding a recall signal, this is the test that should change.
    """
    fixture = f07_degraded_scan(RECALL_COLLAPSE)
    path = tmp_path / "recall.pdf"
    path.write_bytes(fixture.data)

    metrics, result = ocr_page(reader, engine, path, 1)
    clean_metrics, _ = ocr_page(reader, engine, write(tmp_path, f06_clean_scan()), 1)

    assert metrics.word_count < clean_metrics.word_count * 0.5, (
        "the fixture no longer loses most of its text; R12 may need re-measuring"
    )
    assert metrics.page_conf > 70.0, "confidence fell, so the gap did not manifest here"
    assert metrics.verdict is not OcrVerdict.ESCALATE

    rate = word_error_rate(" ".join(fixture.pages[0]), result.text)
    assert rate > 0.5, f"word error rate {rate:.3f} — most of the page should be missing"


# --- F10b: a garbage text layer over a good scan --------------------------------------


def test_f10b_output_derives_from_ocr_not_from_the_garbage_text_layer(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """TEST_STRATEGY.md §1's second assertion for F10b, testable for the first time.

    The fixture the routing tests use has a garbage text layer and nothing else, so it can
    only be refused — there is no way to check that the output "derives from OCR" when there
    is no output. This one puts the same mis-mapped layer over F06's clean raster.

    That makes it the sharpest test of rule 3 in the suite: the text layer extracts
    perfectly and is completely wrong, so a pipeline that preferred it would emit fluent,
    confident nonsense rather than fail visibly. The check is therefore two-sided — the real
    words must be present *and* the mis-mapped ones absent.
    """
    fixture = f10b_mis_decoded_over_scan()
    path = tmp_path / "F10b-scan.pdf"
    path.write_bytes(fixture.data)

    result = convert_pdf(reader, storage, path, ocr_engine=TesseractEngine())
    markdown = result.document.markdown

    assert [page.route for page in result.results] == [Route.OCR]
    assert [page.status for page in result.results] == [PageStatus.OK]

    truth = " ".join(fixture.pages[0])
    rate = word_error_rate(truth, markdown)
    assert rate < 0.4, f"word error rate {rate:.3f} — the scan was not recovered"

    assert "apparatus" in markdown, "the real text is missing"
    assert mis_map("apparatus") not in markdown, "the mis-mapped text layer reached the output"
    assert check_document(markdown) == []
