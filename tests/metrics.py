"""Measuring the §3 metric envelope over the OCR fixtures.

Lives in `tests/` rather than in the package because it needs the fixture generators, which
are test-only: the package must never import from `tests`, and the generators are where the
ground truth lives. `scripts/baseline.py` and `tests/test_baseline.py` both import from
here so that establishing a baseline and checking against one measure the same way — a
harness where those two differed would compare a number to a differently-computed number
and call the difference a regression.
"""

from __future__ import annotations

from pathlib import Path

from pdfepub2md.calibration import Measurement, word_error_rate
from pdfepub2md.convert import ConversionResult, convert_pdf
from pdfepub2md.extract.tesseract import TesseractEngine
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.schemas import JobFlags
from pdfepub2md.store import Storage
from tests.fixtures.gen.pdfs import PdfFixture
from tests.fixtures.gen.scans import (
    f06_clean_scan,
    f07_degraded_scan,
    f08_photographed_insert,
    f09_mixed_document,
    f10b_mis_decoded_over_scan,
)

#: §3 names F06 to F09. F10b-scan joins them because it is an OCR fixture by construction —
#: its whole assertion is that the output derives from OCR rather than from the garbage text
#: layer sitting on top, which is exactly a word-error-rate question.
FIXTURES = {
    "F06": f06_clean_scan,
    "F07": f07_degraded_scan,
    "F08": f08_photographed_insert,
    "F09": f09_mixed_document,
    "F10b-scan": f10b_mis_decoded_over_scan,
}

#: The baseline is recorded with egress off, so `allow_vision: false`.
#:
#: This is a deliberate limitation and it is recorded in the file rather than hidden: no
#: vision cassettes exist yet, and inventing one — feeding the model the ground truth and
#: calling the resulting agreement a measurement — would put a fabricated number in a file
#: whose entire purpose is that its numbers were measured. Escalating pages therefore land
#: on FAILED `vision_disabled`, which is a real and reproducible outcome, and the agreement
#: distribution stays empty until there is something honest to put in it.
BASELINE_FLAGS = JobFlags(allow_vision=False)

NOTE = (
    "Measured, never asserted (TEST_STRATEGY.md §3). Recorded with allow_vision=false, so "
    "escalating pages are FAILED vision_disabled and the agreement distribution is empty "
    "until vision cassettes are recorded. Re-establish with scripts/baseline.py --update "
    "after any Tesseract or PyMuPDF change (§4's recalibration trigger)."
)


def ground_truth(fixture: PdfFixture) -> str:
    """The fixture's own text, flattened. Exact by construction — it was generated."""
    return " ".join(" ".join(page) for page in fixture.pages)


def convert_fixture(name: str, workspace: Path) -> tuple[ConversionResult, PdfFixture]:
    fixture = FIXTURES[name]()
    workspace.mkdir(parents=True, exist_ok=True)
    source = workspace / f"{name}.pdf"
    source.write_bytes(fixture.data)

    result = convert_pdf(
        PyMuPdfReader(),
        Storage(workspace / "data").ensure(),
        source,
        flags=BASELINE_FLAGS,
        ocr_engine=TesseractEngine(),
        original_name=source.name,
    )
    return result, fixture


def measure(name: str, workspace: Path) -> Measurement:
    """Compute §3's four figures for one fixture."""
    result, fixture = convert_fixture(name, workspace)

    agreements = tuple(
        page.fabrication.ocr_vision_agreement
        for page in result.results
        if page.fabrication is not None
    )
    sidecar = result.sidecar
    engine = TesseractEngine()

    return Measurement(
        fixture=name,
        # Against the document's whole text rather than page by page: a page-wise score
        # would need the emitted pages to line up with the ground-truth pages, and a
        # dropped page would then be compared against the wrong text and score as noise
        # rather than as the total loss it is.
        word_error_rate=word_error_rate(ground_truth(fixture), result.document.markdown),
        statuses=tuple(page.status.value for page in result.results),
        agreements=agreements,
        token_count=sidecar.token_count if sidecar else _local_tokens(result),
        token_count_method=sidecar.token_count_method if sidecar else "local_bytes_div_4",
        tool_versions={
            "pymupdf": PyMuPdfReader().library_version,
            "tesseract": engine.tool_version,
        },
    )


def _local_tokens(result: ConversionResult) -> int:
    """§10's local method, for a conversion clean enough that no sidecar was written.

    The sidecar is only written when something was not `ok`, so a fixture that converts
    perfectly has no sidecar to read a token count from — and the token count is still one
    of §3's four figures.
    """
    from pdfepub2md.assemble.sidecar import LocalTokenCounter  # noqa: PLC0415 - narrow use

    return LocalTokenCounter().count(result.document.markdown)
