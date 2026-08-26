"""M1 acceptance: a born-digital PDF converts end to end and the output conforms.

The plan's stated M1 goal, and the WP06/WP10 acceptance criteria that do not need OCR.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from pdfepub2md import APPLICATION
from pdfepub2md.contract import check_document
from pdfepub2md.contract.rules import PAGE_ANCHOR_RE
from pdfepub2md.convert import UnsupportedRoute, convert_pdf
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.store import Storage
from tests.fixtures.gen.pdfs import PdfFixture


def normalise(text: str) -> str:
    return " ".join(text.split())


def body_of(markdown: str) -> str:
    """Everything after the front matter."""
    return markdown.split("---\n", 2)[2]


def test_f01_converts_end_to_end(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path, f01: PdfFixture
) -> None:
    result = convert_pdf(reader, storage, f01_path)
    assert result.output_path.exists()
    assert result.output_path.read_bytes() == result.document.markdown.encode("utf-8")


def test_f01_output_passes_the_contract_validator(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    """TEST_STRATEGY.md §5: "Every fixture output MUST pass the validator"."""
    result = convert_pdf(reader, storage, f01_path)
    assert check_document(result.document.markdown) == []


def test_f01_body_text_equals_ground_truth(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path, f01: PdfFixture
) -> None:
    """F01's binary assertion: "emitted body text equals ground truth after whitespace
    normalisation"."""
    result = convert_pdf(reader, storage, f01_path)
    body = normalise(body_of(result.document.markdown))
    for paragraph in f01.paragraphs():
        assert normalise(paragraph) in body


def test_every_paragraph_is_one_line(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path, f01: PdfFixture
) -> None:
    """§12 forbids hard wrapping. The fixture is physically wrapped by the generator, so
    this proves the wrap was undone rather than never present."""
    result = convert_pdf(reader, storage, f01_path)
    lines = [line for line in body_of(result.document.markdown).split("\n") if line.strip()]
    prose = [line for line in lines if not line.startswith(("#", "<!--"))]
    assert len(prose) == len(f01.paragraphs())


def test_front_matter_matches_the_contract(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    """§11 fixes the field set and their sources."""
    result = convert_pdf(reader, storage, f01_path)
    front = result.document.markdown.split("---\n")[1]
    assert 'title: "The Measurement Problem"' in front
    assert 'source: "measurement-problem.pdf"' in front
    assert f'sha256: "{result.file_sha256}"' in front
    assert "pages: 2" in front
    assert f'generator: "{APPLICATION}"' in front


def test_every_page_gets_exactly_one_anchor(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    """§7: every page boundary emits an anchor, and Assemble is its only source."""
    result = convert_pdf(reader, storage, f01_path)
    anchors = [
        line
        for line in result.document.markdown.split("\n")
        if PAGE_ANCHOR_RE.match(line.strip())
    ]
    assert anchors == ["<!-- p.1 -->", "<!-- p.2 -->"]


def test_the_document_has_exactly_one_h1_from_metadata(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    result = convert_pdf(reader, storage, f01_path)
    headings = re.findall(r"^# (.+)$", result.document.markdown, re.M)
    assert headings == ["The Measurement Problem"]
    assert result.document.structural_map[0].level == 1


def test_the_source_blob_is_stored_content_addressed(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    result = convert_pdf(reader, storage, f01_path)
    assert storage.blob(result.file_sha256).read_bytes() == f01_path.read_bytes()


def test_blank_pages_emit_an_anchor_and_nothing_else(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path, f18: PdfFixture
) -> None:
    """F18: "Blank pages emit anchor only; page numbering in anchors remains physical"."""
    path = tmp_path / "blanks.pdf"
    path.write_bytes(f18.data)
    result = convert_pdf(reader, storage, path)

    lines = [line for line in result.document.markdown.split("\n") if line.strip()]
    anchors = [line for line in lines if PAGE_ANCHOR_RE.match(line)]
    assert anchors == ["<!-- p.1 -->", "<!-- p.2 -->", "<!-- p.3 -->", "<!-- p.4 -->"]

    second = lines.index("<!-- p.2 -->")
    assert lines[second + 1] == "<!-- p.3 -->", "a blank page emitted content"
    assert check_document(result.document.markdown) == []


def test_a_scanned_page_is_refused_rather_than_silently_dropped(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path, f01: PdfFixture
) -> None:
    """M1 has no OCR route. Decision D3 forbids silent degradation, and no ReasonCode
    means "not implemented", so the honest outcome is a refusal naming the pages."""
    import pymupdf  # noqa: TID251 - building an image-only page needs the writer API

    source = pymupdf.open("pdf", f01.data)
    scanned = pymupdf.open()
    for number in range(source.page_count):
        pixmap = source[number].get_pixmap(dpi=72)
        page = scanned.new_page(width=pixmap.width, height=pixmap.height)
        page.insert_image(page.rect, pixmap=pixmap)
    path = tmp_path / "scanned.pdf"
    scanned.save(path)
    source.close()
    scanned.close()

    with pytest.raises(UnsupportedRoute) as raised:
        convert_pdf(reader, storage, path)
    assert raised.value.pages == (1, 2)
    assert not list(storage.out.rglob("*.md")), "refused conversion must write nothing"
