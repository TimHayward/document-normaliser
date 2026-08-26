"""WP05 acceptance against real PDFs: the reader seam, inventory and F01 routing."""

from __future__ import annotations

from pathlib import Path

import pytest

from pdfepub2md.pdf import BlockType, Encrypted, ParseError, PdfReader, inventory_for_path
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.schemas import RouteChoice
from tests.fixtures.gen.pdfs import PdfFixture


def test_the_implementation_satisfies_the_seam(reader: PyMuPdfReader) -> None:
    """If this ever fails, the swap RISKS.md R1 may require is no longer a drop-in."""
    assert isinstance(reader, PdfReader)


def test_page_numbers_are_one_based(
    reader: PyMuPdfReader, f01_path: Path, f01: PdfFixture
) -> None:
    """The framework numbers pages from 1 everywhere — signals, anchors, sidecar entries.
    The 0-based conversion lives in exactly one place inside the reader.

    Asserted against each page's own first words, so page 1 and page 2 cannot be
    confused with one another and an off-by-one cannot pass.
    """
    doc = reader.open(f01_path)
    try:
        assert reader.page_count(doc) == f01.page_count
        for number, page in enumerate(f01.pages, start=1):
            opening = " ".join(page[0].split()[:6])
            assert opening in " ".join(reader.page_text(doc, number).split())
        with pytest.raises(ParseError):
            reader.page_text(doc, f01.page_count + 1)
    finally:
        reader.close(doc)


def test_page_size_is_reported(reader: PyMuPdfReader, f01_path: Path) -> None:
    """OUTPUT_CONTRACT.md §10 needs the page box to judge column gaps and full-width
    blocks; block extents alone would misjudge a single-column page as narrow."""
    doc = reader.open(f01_path)
    try:
        size = reader.page_size(doc, 1)
        assert size.width == pytest.approx(595.27, abs=0.5)
        assert size.height == pytest.approx(841.89, abs=0.5)
    finally:
        reader.close(doc)


def test_blocks_carry_text_spans_with_sizes(reader: PyMuPdfReader, f01_path: Path) -> None:
    doc = reader.open(f01_path)
    try:
        blocks = reader.page_blocks(doc, 1)
        assert blocks
        assert all(block.type is BlockType.TEXT for block in blocks)
        sizes = {span.size for block in blocks for line in block.lines for span in line.spans}
        assert sizes == {11.0}
    finally:
        reader.close(doc)


def test_a_born_digital_page_has_no_image_coverage(
    reader: PyMuPdfReader, f01_path: Path
) -> None:
    doc = reader.open(f01_path)
    try:
        assert reader.page_image_coverage(doc, 1) == 0.0
    finally:
        reader.close(doc)


def test_render_produces_a_png(reader: PyMuPdfReader, f01_path: Path) -> None:
    doc = reader.open(f01_path)
    try:
        assert reader.render_png(doc, 1, dpi=72).startswith(b"\x89PNG\r\n\x1a\n")
    finally:
        reader.close(doc)


def test_a_non_pdf_raises_parse_error(reader: PyMuPdfReader, tmp_path: Path) -> None:
    """F15: truncated bytes with a .pdf extension. PIPELINE.md §2 classes this
    deterministic, mapping to FAILED ``pdf_parse_error``."""
    path = tmp_path / "corrupt.pdf"
    path.write_bytes(b"%PDF-1.7\nthen nothing but noise")
    with pytest.raises(ParseError):
        reader.open(path)


def test_an_encrypted_pdf_without_a_password_raises_encrypted(
    reader: PyMuPdfReader, tmp_path: Path, f01: PdfFixture
) -> None:
    """F14. PIPELINE.md §2 maps this to REJECTED ``encrypted_no_password``, and the same
    file must process normally once the password is supplied."""
    import pymupdf  # noqa: TID251 - constructing the fixture needs the writer API

    source = pymupdf.open("pdf", f01.data)
    encrypted_path = tmp_path / "locked.pdf"
    source.save(
        encrypted_path,
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        owner_pw="owner-secret",
        user_pw="user-secret",
    )
    source.close()

    with pytest.raises(Encrypted):
        reader.open(encrypted_path)

    doc = reader.open(encrypted_path, password="user-secret")
    try:
        assert reader.page_count(doc) == 2
    finally:
        reader.close(doc)


# --- inventory ----------------------------------------------------------------------


def test_f01_routes_every_page_to_the_text_layer(reader: PyMuPdfReader, f01_path: Path) -> None:
    """TEST_STRATEGY.md F01: "all pages route ``text_layer``"."""
    inventory = inventory_for_path(reader, f01_path)
    assert inventory.page_count == 2
    assert [decision.route for decision in inventory.routes] == [RouteChoice.TEXT_LAYER] * 2
    assert [decision.rule_fired for decision in inventory.routes] == [5, 5]


def test_inventory_records_signals_for_every_page(reader: PyMuPdfReader, f01_path: Path) -> None:
    inventory = inventory_for_path(reader, f01_path)
    for signals in inventory.signals:
        assert signals.chars > 200
        assert signals.replacement_ratio == 0.0
        assert signals.image_coverage == 0.0
        assert signals.lexicon_hit_rate >= 0.40


def test_short_pages_route_correctly(reader: PyMuPdfReader, tmp_path: Path) -> None:
    """A one-paragraph abstract with a perfect text layer must stay on it.

    This is the regression that motivated R8. Under the old document-attestation rule,
    ``lexicon_hit_rate`` was length-dependent — a token used once in a short document was
    not attested by it — and the rate only crossed rule 3's 0.40 threshold at roughly 700
    characters of prose. A title page, an abstract or a short letter therefore routed to
    OCR and could escalate to the paid vision path, all while its text layer was perfectly
    readable. Membership in a fixed vocabulary has no such length dependence.
    """
    from reportlab.pdfgen.canvas import Canvas

    from tests.fixtures.gen.pdfs import MARGIN, PAGE_HEIGHT, _draw_paragraph

    abstract = (
        "We report a measurement of the branching fraction in a regime where "
        "conventional treatments predict suppression."
    )
    path = tmp_path / "abstract.pdf"
    canvas = Canvas(str(path))
    _draw_paragraph(canvas, abstract, MARGIN, PAGE_HEIGHT - MARGIN, 480.0, 11.0)
    canvas.save()

    inventory = inventory_for_path(reader, path)
    decision = inventory.routes[0]
    assert decision.route is RouteChoice.TEXT_LAYER
    assert decision.rule_fired == 5
    assert decision.signals.lexicon_hit_rate > 0.90
    assert inventory.warnings == ()


def test_inventory_takes_the_title_from_metadata(reader: PyMuPdfReader, f01_path: Path) -> None:
    """OUTPUT_CONTRACT.md §2 prefers the metadata title for the document H1."""
    assert inventory_for_path(reader, f01_path).title == "The Measurement Problem"


def test_blank_pages_route_to_ocr_by_rule_one(
    reader: PyMuPdfReader, tmp_path: Path, f18: PdfFixture
) -> None:
    """F18. PIPELINE.md §3 notes blank pages resolve at rule 1, and OCR of an empty render
    yields no words, so the page ends up emitting nothing but its anchor."""
    path = tmp_path / "blanks.pdf"
    path.write_bytes(f18.data)
    inventory = inventory_for_path(reader, path)

    assert inventory.page_count == 4
    assert [decision.route for decision in inventory.routes] == [
        RouteChoice.TEXT_LAYER,
        RouteChoice.OCR,
        RouteChoice.OCR,
        RouteChoice.TEXT_LAYER,
    ]
    assert [decision.rule_fired for decision in inventory.routes] == [5, 1, 1, 5]


# --- routing rule 2, and whether this reader can ever fire it (RISKS.md R14) -----------


def broken_tounicode_pdf(text: str) -> bytes:
    """A PDF whose embedded font carries a ToUnicode CMap mapping every code to U+FFFD.

    This is F10a's stated construction: "text layer with corrupted ToUnicode emitting
    replacement characters". The map really is present and really is corrupt — the point of
    the test is what the *reader* does with it.
    """
    import pymupdf  # noqa: TID251 - constructing a deliberately broken font needs the writer

    codes = list(range(0x200))
    blocks = [
        b"%d beginbfchar\n%s\nendbfchar"
        % (
            len(codes[start : start + 100]),
            b"\n".join(b"<%04X> <FFFD>" % code for code in codes[start : start + 100]),
        )
        for start in range(0, len(codes), 100)
    ]
    cmap = (
        b"/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
        b"/CIDSystemInfo <</Registry (Adobe) /Ordering (UCS) /Supplement 0>> def\n"
        b"/CMapName /Adobe-Identity-UCS def\n/CMapType 2 def\n"
        b"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
        + b"\n".join(blocks)
        + b"\nendcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n"
    )

    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_font(fontname="brk", fontbuffer=pymupdf.Font("helv").buffer)
    page.insert_text((72, 700), text, fontname="brk", fontsize=11)

    doc = pymupdf.open("pdf", doc.tobytes())
    for xref in range(1, doc.xref_length()):
        if doc.xref_get_key(xref, "Type")[1] != "/Font":
            continue
        if doc.xref_get_key(xref, "Subtype")[1] != "/Type0":
            continue
        stream = doc.get_new_xref()
        doc.update_object(
            stream,
            "<</Type/CMap/CMapName/Adobe-Identity-UCS"
            "/CIDSystemInfo<</Registry(Adobe)/Ordering(UCS)/Supplement 0>>>>",
        )
        doc.update_stream(stream, cmap)
        doc.xref_set_key(xref, "ToUnicode", f"{stream} 0 R")
    return doc.tobytes()


def test_a_corrupted_tounicode_map_does_not_produce_replacement_characters(
    reader: PyMuPdfReader, tmp_path: Path
) -> None:
    """RISKS.md R14. TEST_STRATEGY.md F10a is not buildable against this reader.

    Rule 2 fires on ``replacement_ratio >= 0.05``, and F10a exists to give it a true
    positive: a text layer whose broken ToUnicode map "emits replacement characters".
    MuPDF does not emit them. Faced with a corrupt map it falls back to the font's own
    glyph indices and returns *consistently mis-decoded* text — which is F10b's failure
    mode, arrived at by F10a's cause, and caught by rule 3 rather than rule 2.

    Asserting the current behaviour, not endorsing it: if a PyMuPDF upgrade starts emitting
    U+FFFD here, this fails and R14 can be revisited with F10a finally constructible.
    """
    path = tmp_path / "f10a-attempt.pdf"
    path.write_bytes(broken_tounicode_pdf("The apparatus records a definite outcome"))

    doc = reader.open(path)
    try:
        extracted = reader.page_text(doc, 1)
    finally:
        reader.close(doc)

    assert extracted.strip(), "the page extracted nothing at all; the fixture is broken"
    assert "\ufffd" not in extracted, (
        "PyMuPDF now emits U+FFFD for a corrupt ToUnicode map — rule 2 has become "
        "reachable and R14 should be reopened with F10a built for real"
    )
    assert extracted.strip() != "The apparatus records a definite outcome", (
        "the corruption had no effect at all; the fixture no longer models a broken map"
    )


def test_the_mis_decoded_result_is_still_caught_by_rule_3(
    reader: PyMuPdfReader, tmp_path: Path
) -> None:
    """R14's saving grace, and the reason it is minor rather than serious.

    A corrupt ToUnicode map still routes away from its unusable text layer — just by the
    lexicon rule rather than the replacement-character rule. The file is handled correctly;
    only the *explanation* recorded in ``rule_fired`` differs from what §3 anticipated.
    """
    path = tmp_path / "f10a-attempt.pdf"
    path.write_bytes(broken_tounicode_pdf("The apparatus records a definite outcome"))

    inventory = inventory_for_path(reader, path)
    decision = inventory.route_for(1)

    assert decision.route is RouteChoice.OCR
    assert decision.rule_fired == 3
    assert decision.signals.replacement_ratio == 0.0
