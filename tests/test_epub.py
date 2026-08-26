"""WP09 acceptance: F11, F12, F13 and the per-item failure rule (PIPELINE.md §7)."""

from __future__ import annotations

import zipfile
from io import BytesIO
from pathlib import Path

import pytest

from pdfepub2md.contract import check_document, check_fragment
from pdfepub2md.convert import convert_epub_file, convert_file, is_epub
from pdfepub2md.epub import (
    NOTES_UNRESOLVED,
    ArchiveBomb,
    DrmProtected,
    EpubContainer,
    EpubParseError,
    convert_epub,
)
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.schemas import ItemUnit, PageStatus, Route
from pdfepub2md.store import Storage
from tests.fixtures.gen.epubs import (
    F11_ALT,
    F11_PARAGRAPHS,
    F11_SPINE,
    F11_TITLE,
    F12_CROSS_NOTE_TEXT,
    F12_LEGACY_NOTE_TEXT,
    F12_NOTE_TEXT,
    EpubFixture,
    f11_standard_epub3,
    f12_epub_type_footnotes,
    f13_drm_epub,
    f13_font_obfuscation_only,
    malformed_spine_item,
)


def write(tmp_path: Path, fixture: EpubFixture, name: str = "book.epub") -> Path:
    path = tmp_path / name
    path.write_bytes(fixture.data)
    return path


# --- F11 --------------------------------------------------------------------------


def test_f11_items_follow_spine_order(tmp_path: Path) -> None:
    """F11: "Item order equals spine order". The manifest lists an image too; only the
    spine defines what the book *is*."""
    book = convert_epub(write(tmp_path, f11_standard_epub3()))
    assert [result.unit.href for result in book.results] == list(F11_SPINE)


def test_f11_every_item_is_ok(tmp_path: Path) -> None:
    """§7: no confidence machinery — EPUB text is authoritative."""
    book = convert_epub(write(tmp_path, f11_standard_epub3()))
    assert {result.status for result in book.results} == {PageStatus.OK}
    assert {result.route for result in book.results} == {Route.TEXT_LAYER}


def test_f11_body_text_survives(tmp_path: Path) -> None:
    book = convert_epub(write(tmp_path, f11_standard_epub3()))
    combined = " ".join(result.markdown_fragment for result in book.results)
    for paragraph in F11_PARAGRAPHS:
        assert paragraph in combined


def test_f11_figure_markers_carry_alt_text(tmp_path: Path) -> None:
    """F11: "figure markers carry alt text". §5 emits a marker, never the image."""
    book = convert_epub(write(tmp_path, f11_standard_epub3()))
    combined = "\n".join(result.markdown_fragment for result in book.results)
    assert f"[Figure 1: {F11_ALT}]" in combined
    assert "fig.png" not in combined, "an image reference leaked into the output"


def test_f11_anchors_are_present_per_item(tmp_path: Path, storage: Storage) -> None:
    """F11: "anchors present per item". §7 anchors are item-scoped for EPUB."""
    result = convert_epub_file(storage, write(tmp_path, f11_standard_epub3()))
    for href in F11_SPINE:
        assert f"<!-- item: {href} -->" in result.document.markdown


def test_f11_output_conforms(tmp_path: Path, storage: Storage) -> None:
    result = convert_epub_file(storage, write(tmp_path, f11_standard_epub3()))
    assert check_document(result.document.markdown) == []


def test_f11_has_exactly_one_h1_despite_three_chapter_h1s(
    tmp_path: Path, storage: Storage
) -> None:
    """Each spine item opens with its own ``h1``. §2 permits one H1 per *document*, and §7
    demotes item headings so the document H1 stays unique."""
    result = convert_epub_file(storage, write(tmp_path, f11_standard_epub3()))
    assert result.document.markdown.count("\n# ") == 1
    assert result.document.structural_map[0].text == F11_TITLE


def test_f11_title_comes_from_the_opf(tmp_path: Path, storage: Storage) -> None:
    result = convert_epub_file(storage, write(tmp_path, f11_standard_epub3()))
    assert result.document.front_matter.title == F11_TITLE


def test_f11_emits_no_page_count(tmp_path: Path, storage: Storage) -> None:
    """§11 emits ``pages`` for PDF only; an EPUB has no physical pages to count."""
    result = convert_epub_file(storage, write(tmp_path, f11_standard_epub3()))
    assert result.document.front_matter.pages is None
    assert "pages:" not in result.document.markdown.split("---")[1]


def test_f11_table_becomes_a_pipe_table(tmp_path: Path, storage: Storage) -> None:
    """§3, rendered by the same code the PDF route uses, so the two cannot drift."""
    result = convert_epub_file(storage, write(tmp_path, f11_standard_epub3()))
    assert "| Region | Q1 |" in result.document.markdown
    assert "| North | 4,120 |" in result.document.markdown


def test_f11_fragments_carry_no_anchors(tmp_path: Path) -> None:
    """INTERFACES.md §4 reserves anchors for Assemble, on every route alike."""
    book = convert_epub(write(tmp_path, f11_standard_epub3()))
    for result in book.results:
        assert check_fragment(result.markdown_fragment) == []


# --- F12 --------------------------------------------------------------------------


def test_f12_notes_become_gfm_footnotes(tmp_path: Path, storage: Storage) -> None:
    """F12: "Notes emitted as GFM footnotes"."""
    result = convert_epub_file(storage, write(tmp_path, f12_epub_type_footnotes()))
    markdown = result.document.markdown
    for text in (F12_NOTE_TEXT, F12_CROSS_NOTE_TEXT, F12_LEGACY_NOTE_TEXT):
        assert any(
            line.startswith("[^") and text in line for line in markdown.split("\n")
        ), f"note not emitted as a definition: {text}"


def test_f12_note_bodies_are_absent_from_their_original_position(
    tmp_path: Path, storage: Storage
) -> None:
    """F12's second assertion. §4 suppresses the resolved body where it was printed, so
    the text appears once — as the definition — rather than twice."""
    result = convert_epub_file(storage, write(tmp_path, f12_epub_type_footnotes()))
    markdown = result.document.markdown
    for text in (F12_NOTE_TEXT, F12_CROSS_NOTE_TEXT, F12_LEGACY_NOTE_TEXT):
        assert markdown.count(text) == 1


def test_f12_references_are_marked_where_the_link_was(
    tmp_path: Path, storage: Storage
) -> None:
    """§4: the note travels near its reference, so the marker lands inside the sentence."""
    result = convert_epub_file(storage, write(tmp_path, f12_epub_type_footnotes()))
    markdown = result.document.markdown
    assert "A claim needing support[^1]." in markdown


def test_f12_resolves_a_note_in_another_item(tmp_path: Path) -> None:
    """§7 permits "in-item or cross-item via manifest href". An in-item-only implementation
    would pass every other assertion here and silently fail real books, whose endnotes live
    in their own file."""
    book = convert_epub(write(tmp_path, f12_epub_type_footnotes()))
    chapter = book.results[0].markdown_fragment
    assert F12_CROSS_NOTE_TEXT in chapter, "cross-item note did not travel to its reference"
    assert book.results[1].markdown_fragment.strip() == "", "note body left in place"


def test_f12_resolves_the_epub2_legacy_shape(tmp_path: Path) -> None:
    """§7's heuristic for books predating ``epub:type``: the target carries a class
    containing "note". Marked [unverified] in the framework, so pinned here."""
    book = convert_epub(write(tmp_path, f12_epub_type_footnotes()))
    assert "A legacy reference[^3]." in book.results[0].markdown_fragment


def test_f12_reports_no_unresolved_notes(tmp_path: Path) -> None:
    book = convert_epub(write(tmp_path, f12_epub_type_footnotes()))
    assert book.warnings == ()


def test_f12_output_conforms(tmp_path: Path, storage: Storage) -> None:
    """The validator pairs every footnote reference with a definition document-wide."""
    result = convert_epub_file(storage, write(tmp_path, f12_epub_type_footnotes()))
    assert check_document(result.document.markdown) == []


def test_an_unresolvable_reference_is_reported(tmp_path: Path) -> None:
    """§7's fallback: unresolved notes stay plain and the sidecar records the condition.
    Silence would leave a reader unable to tell a book with no notes from one whose notes
    were dropped."""
    from tests.fixtures.gen.epubs import CONTAINER_XML, _build, _document, _opf

    chapter = _document(
        '<p>A claim<a epub:type="noteref" href="#missing">1</a>.</p>', "Chapter"
    )
    data = _build(
        {
            "META-INF/container.xml": CONTAINER_XML,
            "OEBPS/content.opf": _opf(
                "Dangling", [("ch01", "ch01.xhtml", "application/xhtml+xml")], ["ch01"]
            ),
            "OEBPS/ch01.xhtml": chapter,
        }
    )
    path = tmp_path / "dangling.epub"
    path.write_bytes(data)

    book = convert_epub(path)
    assert book.warnings == (NOTES_UNRESOLVED,)
    assert "[^" not in book.results[0].markdown_fragment, "emitted a dangling reference"


# --- F13 and the other refusals ---------------------------------------------------


def test_f13_is_rejected_as_drm_protected(tmp_path: Path) -> None:
    """F13: REJECTED ``drm_protected``, no extraction attempted."""
    with pytest.raises(DrmProtected):
        convert_epub(write(tmp_path, f13_drm_epub()))


def test_f13_refuses_before_reading_any_content(tmp_path: Path) -> None:
    """"No extraction attempted" is a claim about ordering, not just about output.

    The fixture's chapter is perfectly readable, so a refusal proves the encryption check
    ran *first* rather than that reading happened to fail.
    """
    path = write(tmp_path, f13_drm_epub())
    with pytest.raises(DrmProtected):
        EpubContainer(path)


def test_a_drm_epub_still_sniffs_as_an_epub(tmp_path: Path) -> None:
    """It must, or intake would reject it as an unknown type instead of with the
    ``drm_protected`` reason F13 requires."""
    assert is_epub(write(tmp_path, f13_drm_epub()))


def test_font_obfuscation_only_is_also_rejected(tmp_path: Path) -> None:
    """RISKS.md R9's known false rejection, pinned rather than hidden.

    The rule refuses any ``encryption.xml`` because distinguishing entry types risks
    silently dropping encrypted content. If R9 is ever revisited with data, this test is
    the one that should change.
    """
    with pytest.raises(DrmProtected):
        convert_epub(write(tmp_path, f13_font_obfuscation_only()))


def test_an_archive_bomb_is_refused(tmp_path: Path) -> None:
    """ARCHITECTURE.md §8: a member expanding beyond 200:1 is refused."""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", zipfile.ZIP_STORED)
        archive.writestr("META-INF/container.xml", "x" * 5_000_000)
    path = tmp_path / "bomb.epub"
    path.write_bytes(buffer.getvalue())

    with pytest.raises(ArchiveBomb), EpubContainer(path) as container:
        assert container.opf_path


def test_a_malformed_container_fails_the_file(tmp_path: Path) -> None:
    """§7: a malformed container or OPF is deterministic and fails the whole file."""
    path = tmp_path / "broken.epub"
    path.write_bytes(b"not a zip at all")
    with pytest.raises(EpubParseError):
        convert_epub(path)


def test_a_malformed_spine_item_is_skipped_and_the_file_continues(tmp_path: Path) -> None:
    """§7: "a single malformed spine item is skipped with a page-style failure marker and
    the file continues". A book with one broken chapter is still worth reading."""
    book = convert_epub(write(tmp_path, malformed_spine_item()))

    statuses = [result.status for result in book.results]
    assert statuses == [PageStatus.OK, PageStatus.FAILED, PageStatus.OK]
    assert book.results[1].failure_reason is not None
    assert book.results[1].failure_reason.value == "epub_parse_error"
    assert "The third chapter." in book.results[2].markdown_fragment


def test_a_failed_item_emits_its_marker_in_the_document(
    tmp_path: Path, storage: Storage
) -> None:
    """§9: a failed unit emits exactly the failure marker and nothing else."""
    result = convert_epub_file(storage, write(tmp_path, malformed_spine_item()))
    assert "extraction failed (epub_parse_error)" in result.document.markdown
    assert check_document(result.document.markdown) == []


# --- dispatch ---------------------------------------------------------------------


def test_convert_file_dispatches_on_sniffed_format(
    tmp_path: Path, storage: Storage, f01_path: Path
) -> None:
    """§1 sniffs magic bytes; the extension is never consulted. Here the EPUB is named
    ``.pdf`` deliberately."""
    misnamed = write(tmp_path, f11_standard_epub3(), name="actually-an-epub.pdf")

    epub_result = convert_file(PyMuPdfReader(), storage, misnamed)
    assert isinstance(epub_result.results[0].unit, ItemUnit)

    pdf_result = convert_file(PyMuPdfReader(), storage, f01_path)
    assert not isinstance(pdf_result.results[0].unit, ItemUnit)


def test_a_pdf_does_not_sniff_as_an_epub(f01_path: Path) -> None:
    assert not is_epub(f01_path)
