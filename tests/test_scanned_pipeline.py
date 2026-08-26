"""The scanned-page path end to end (PIPELINE.md §5 → §6).

Driven by a stub OCR engine rather than Tesseract. That is what the ``OcrEngine`` seam is
for: the wiring — render, assess, escalate or not, assemble, flag in the output, record in
the sidecar — is the part that can be wrong in ways a binary would not reveal, and it is
fully exercisable without one.

The engine is scripted per test so each acceptance band and each fabrication outcome can be
driven deliberately, which a real scan could not do reproducibly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from pdfepub2md.contract import check_document
from pdfepub2md.convert import UnsupportedRoute, convert_pdf
from pdfepub2md.extract.ocr import OcrResult, OcrWord
from pdfepub2md.extract.vision import CassetteClient, VisionResponse
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.schemas import JobFlags, PageStatus, ReasonCode, Route
from pdfepub2md.store import Storage
from tests.fixtures.gen.pdfs import f01_born_digital

CLEAN = "The apparatus records a definite outcome even though the formalism assigns amplitudes"


@dataclass
class StubEngine:
    """An OcrEngine whose output is scripted."""

    text: str = CLEAN
    confidence: float = 92.0
    tool_version: str = "tesseract 5.3.4"
    calls: list[int] = field(default_factory=list)

    def recognise(self, image: bytes) -> OcrResult:
        self.calls.append(len(image))
        if not self.text:
            return OcrResult(words=())
        return OcrResult(
            words=tuple(
                OcrWord(text=word, confidence=self.confidence) for word in self.text.split()
            )
        )


@pytest.fixture
def scanned_pdf(tmp_path: Path) -> Path:
    """A PDF whose pages carry an image and no text layer, so routing sends them to OCR."""
    import pymupdf  # noqa: TID251 - building an image-only page needs the writer API

    source = pymupdf.open("pdf", f01_born_digital().data)
    scanned = pymupdf.open()
    for number in range(source.page_count):
        pixmap = source[number].get_pixmap(dpi=72)
        page = scanned.new_page(width=pixmap.width, height=pixmap.height)
        page.insert_image(page.rect, pixmap=pixmap)
    path = tmp_path / "scanned.pdf"
    scanned.save(path)
    source.close()
    scanned.close()
    return path


# --- the acceptance bands, end to end -------------------------------------------------


def test_a_clean_scan_is_accepted_and_emitted(
    reader: PyMuPdfReader, storage: Storage, scanned_pdf: Path
) -> None:
    """§5: page_conf >= 85 and low_frac <= 0.10 → status ok, no escalation, no cost."""
    engine = StubEngine(confidence=92.0)
    result = convert_pdf(reader, storage, scanned_pdf, ocr_engine=engine)

    assert {page.route for page in result.results} == {Route.OCR}
    assert {page.status for page in result.results} == {PageStatus.OK}
    assert CLEAN in result.document.markdown
    assert engine.calls, "the engine was never called"


def test_a_middling_scan_is_flagged_in_the_output(
    reader: PyMuPdfReader, storage: Storage, scanned_pdf: Path
) -> None:
    """OUTPUT_CONTRACT.md §9: a low_confidence page is preceded by a flag comment, so a
    consuming model can weight or disregard the span."""
    result = convert_pdf(reader, storage, scanned_pdf, ocr_engine=StubEngine(confidence=75.0))

    assert {page.status for page in result.results} == {PageStatus.LOW_CONFIDENCE}
    assert "<!-- extraction: ocr; status: low_confidence -->" in result.document.markdown
    assert check_document(result.document.markdown) == []


def test_a_flagged_page_never_reaches_the_vision_path(
    reader: PyMuPdfReader, storage: Storage, scanned_pdf: Path, tmp_path: Path
) -> None:
    """§5's middle band costs nothing. A cassette client with no recordings would raise if
    it were called, so this asserts the page was never escalated."""
    empty_client = CassetteClient(directory=tmp_path / "no-cassettes")
    result = convert_pdf(
        reader, storage, scanned_pdf, ocr_engine=StubEngine(confidence=75.0),
        vision_client=empty_client,
    )
    assert {page.route for page in result.results} == {Route.OCR}
    assert empty_client.recorded == []


def test_a_blank_page_emits_only_its_anchor(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """§5: a page with nothing on it emits its anchor and nothing else, at status ok.

    A structurally blank page never reaches the engine at all — convert.py filters it before
    rendering — so this asserts the outcome, not the route to it.
    """
    import pymupdf  # noqa: TID251 - building an empty page needs the writer API

    blank = pymupdf.open()
    blank.new_page()
    blank.new_page()
    path = tmp_path / "blank.pdf"
    blank.save(path)
    blank.close()

    engine = StubEngine()
    result = convert_pdf(reader, storage, path, ocr_engine=engine)

    assert {page.status for page in result.results} == {PageStatus.OK}
    assert all(page.markdown_fragment == "" for page in result.results)
    assert check_document(result.document.markdown) == []


def test_a_page_of_unreadable_ink_escalates_rather_than_passing_as_blank(
    reader: PyMuPdfReader, storage: Storage, scanned_pdf: Path, tmp_path: Path
) -> None:
    """RISKS.md R13. A scan degraded past legibility recognises no words — the same
    observation a blank page produces — and used to be emitted as an empty page at status
    ``ok``, losing the whole page silently. ``image_coverage`` separates the two: these
    pages are ~99% ink, so the empty result means unreadable, not absent.

    The counterpart is ``test_a_blank_page_emits_only_its_anchor``. The pair has to be read
    together; either one alone can be satisfied by collapsing the distinction again.
    """
    result = convert_pdf(
        reader,
        storage,
        scanned_pdf,
        ocr_engine=StubEngine(text=""),
        vision_client=None,
        flags=JobFlags(allow_vision=False),
    )

    assert {page.status for page in result.results} == {PageStatus.FAILED}
    assert {page.failure_reason for page in result.results} == {ReasonCode.VISION_DISABLED}
    assert check_document(result.document.markdown) == []


# --- escalation -----------------------------------------------------------------------


def cassette_for(reader: PyMuPdfReader, path: Path, directory: Path, text: str) -> CassetteClient:
    """Record a response for every page of *path*, keyed on its actual render."""
    from pdfepub2md.extract.ocr import RENDER_DPI

    client = CassetteClient(directory=directory)
    doc = reader.open(path)
    try:
        for number in range(1, reader.page_count(doc) + 1):
            image = reader.render_png(doc, number, dpi=RENDER_DPI)
            client.save(image, VisionResponse(text=text, model="claude-opus-5"))
    finally:
        reader.close(doc)
    return client


def test_a_poor_scan_escalates_to_vision(
    reader: PyMuPdfReader, storage: Storage, scanned_pdf: Path, tmp_path: Path
) -> None:
    """§5: page_conf < 70 escalates — the only branch that spends money."""
    client = cassette_for(reader, scanned_pdf, tmp_path / "cassettes", CLEAN)
    result = convert_pdf(
        reader, storage, scanned_pdf,
        ocr_engine=StubEngine(confidence=40.0), vision_client=client,
    )

    assert {page.route for page in result.results} == {Route.VISION}
    assert {page.status for page in result.results} == {PageStatus.OK}
    assert client.recorded, "the vision path was never reached"


def test_an_escalated_page_records_the_model_in_the_sidecar(
    reader: PyMuPdfReader, storage: Storage, scanned_pdf: Path, tmp_path: Path
) -> None:
    """METADATA_SCHEMA.md: ``model_versions`` is required once any page routes vision."""
    client = cassette_for(reader, scanned_pdf, tmp_path / "cassettes", CLEAN)
    result = convert_pdf(
        reader, storage, scanned_pdf,
        ocr_engine=StubEngine(confidence=40.0), vision_client=client,
    )

    assert result.sidecar is not None
    assert result.sidecar.model_versions is not None
    assert result.sidecar.model_versions.vision_model == "claude-opus-5"
    assert result.sidecar.model_versions.prompt_version == "extract-v1"


def test_escalation_writes_a_sidecar_and_names_tesseract(
    reader: PyMuPdfReader, storage: Storage, scanned_pdf: Path, tmp_path: Path
) -> None:
    """``tool_versions`` must name the OCR engine that actually ran — the provenance
    question the sidecar exists to answer."""
    client = cassette_for(reader, scanned_pdf, tmp_path / "cassettes", CLEAN)
    result = convert_pdf(
        reader, storage, scanned_pdf,
        ocr_engine=StubEngine(confidence=40.0), vision_client=client,
    )
    assert result.sidecar is not None
    assert result.sidecar.tool_versions.tesseract == "5.3.4"


def test_a_fabricated_page_is_flagged_suspect_in_the_output(
    reader: PyMuPdfReader, storage: Storage, scanned_pdf: Path, tmp_path: Path
) -> None:
    """F07's assertion end to end. Fluent invented prose over a page OCR could barely read
    reaches the document *flagged*, never silently (§6, §9)."""
    invented = "The committee resolved unanimously to adjourn until the following spring."
    client = cassette_for(reader, scanned_pdf, tmp_path / "cassettes", invented)
    result = convert_pdf(
        reader, storage, scanned_pdf,
        ocr_engine=StubEngine(confidence=30.0), vision_client=client,
    )

    assert {page.status for page in result.results} == {PageStatus.SUSPECT}
    assert "<!-- extraction: vision; status: suspect -->" in result.document.markdown
    assert check_document(result.document.markdown) == []


def test_strict_mode_keeps_suspect_content_out_of_the_document(
    reader: PyMuPdfReader, storage: Storage, scanned_pdf: Path, tmp_path: Path
) -> None:
    invented = "The committee resolved unanimously to adjourn until the following spring."
    client = cassette_for(reader, scanned_pdf, tmp_path / "cassettes", invented)
    result = convert_pdf(
        reader, storage, scanned_pdf,
        flags=JobFlags(strict=True),
        ocr_engine=StubEngine(confidence=30.0), vision_client=client,
    )

    assert {page.status for page in result.results} == {PageStatus.FAILED}
    assert invented not in result.document.markdown
    assert "extraction failed (vision_failed)" in result.document.markdown


def test_allow_vision_false_fails_escalating_pages_visibly(
    reader: PyMuPdfReader, storage: Storage, scanned_pdf: Path, tmp_path: Path
) -> None:
    """ARCHITECTURE.md §8's zero-egress mode. The cassette client is passed but must never
    be consulted, and the cost of the choice is named page by page."""
    client = cassette_for(reader, scanned_pdf, tmp_path / "cassettes", CLEAN)
    result = convert_pdf(
        reader, storage, scanned_pdf,
        flags=JobFlags(allow_vision=False),
        ocr_engine=StubEngine(confidence=30.0), vision_client=client,
    )

    assert {page.failure_reason for page in result.results} == {ReasonCode.VISION_DISABLED}
    assert client.recorded == [], "vision was consulted despite allow_vision=False"
    assert "extraction failed (vision_disabled)" in result.document.markdown


# --- the refusal that remains ----------------------------------------------------------


def test_no_engine_still_refuses_rather_than_degrading(
    reader: PyMuPdfReader, storage: Storage, scanned_pdf: Path
) -> None:
    """No ReasonCode means "this deployment lacks a prerequisite", so refusing beats
    blaming a setting the user never touched."""
    with pytest.raises(UnsupportedRoute) as raised:
        convert_pdf(reader, storage, scanned_pdf, ocr_engine=None)
    assert "no OCR engine is available" in str(raised.value)


def test_the_render_is_retained_for_escalation(
    reader: PyMuPdfReader, storage: Storage, scanned_pdf: Path
) -> None:
    """§5 keeps the render so an escalation does not rasterise twice. ARCHITECTURE.md §7
    then makes deleting it a hard requirement, which the WP02 lifecycle task owns."""
    result = convert_pdf(reader, storage, scanned_pdf, ocr_engine=StubEngine())
    render = storage.render(result.file_sha256, 1)
    assert render.exists()
    assert render.read_bytes().startswith(b"\x89PNG")


def test_a_mixed_document_uses_both_routes(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """F09's shape: one file, more than one route. Routing is per page, which is the whole
    design intent of PIPELINE.md §3."""
    import pymupdf  # noqa: TID251 - assembling a mixed fixture needs the writer API

    born = pymupdf.open("pdf", f01_born_digital().data)
    mixed = pymupdf.open("pdf", f01_born_digital().data)
    pixmap = born[0].get_pixmap(dpi=72)
    page = mixed.new_page(width=pixmap.width, height=pixmap.height)
    page.insert_image(page.rect, pixmap=pixmap)
    path = tmp_path / "mixed.pdf"
    mixed.save(path)
    born.close()
    mixed.close()

    result = convert_pdf(reader, storage, path, ocr_engine=StubEngine())
    routes = {page.route for page in result.results}
    assert routes == {Route.TEXT_LAYER, Route.OCR}
    assert check_document(result.document.markdown) == []


# --- the dispatcher the CLI actually calls ---------------------------------------------


def test_convert_file_forwards_the_engine_and_client(
    reader: PyMuPdfReader, storage: Storage, scanned_pdf: Path, tmp_path: Path
) -> None:
    """The CLI goes through ``convert_file``, not ``convert_pdf``.

    A regression test with a specific history: the OCR and vision arguments were added to
    ``convert_pdf`` but not forwarded by the dispatcher, so every test passed while the CLI
    raised a TypeError on the first real file.
    """
    from pdfepub2md.convert import convert_file

    client = cassette_for(reader, scanned_pdf, tmp_path / "cassettes", CLEAN)
    result = convert_file(
        reader, storage, scanned_pdf,
        ocr_engine=StubEngine(confidence=40.0), vision_client=client,
    )
    assert {page.route for page in result.results} == {Route.VISION}
    assert client.recorded


def test_convert_file_still_refuses_a_scan_with_no_engine(
    reader: PyMuPdfReader, storage: Storage, scanned_pdf: Path
) -> None:
    from pdfepub2md.convert import convert_file

    with pytest.raises(UnsupportedRoute):
        convert_file(reader, storage, scanned_pdf)


def test_an_epub_ignores_the_engine_and_client(
    storage: Storage, reader: PyMuPdfReader, tmp_path: Path
) -> None:
    """§7 gives EPUB no OCR and no vision path — which is what lets ARCHITECTURE.md §8 say
    EPUB content never leaves the system."""
    from pdfepub2md.convert import convert_file
    from tests.fixtures.gen.epubs import f11_standard_epub3

    path = tmp_path / "book.epub"
    path.write_bytes(f11_standard_epub3().data)
    engine = StubEngine()

    result = convert_file(reader, storage, path, ocr_engine=engine)
    assert engine.calls == []
    assert result.output_path.exists()
