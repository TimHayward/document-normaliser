"""F04 footnotes and endnotes (OUTPUT_CONTRACT.md §4), F17 equations (§6)."""

from __future__ import annotations

import re
from pathlib import Path

from pdfepub2md.assemble.footnotes import resolve
from pdfepub2md.contract import check_document, check_fragment
from pdfepub2md.convert import convert_pdf
from pdfepub2md.extract.text_layer import EQUATION_MARKER
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.store import Storage
from tests.fixtures.gen.pdfs import (
    F04_ENDNOTE,
    F04_FOOTNOTES,
    F17_EQUATION,
    f04_headings,
    f17_equation,
)


def convert(reader: PyMuPdfReader, storage: Storage, tmp_path: Path, fixture, name: str):
    path = tmp_path / name
    path.write_bytes(fixture.data)
    return convert_pdf(reader, storage, path)


# --- §4 footnotes --------------------------------------------------------------------


def test_page_bottom_notes_become_gfm_footnotes(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    markdown = convert(reader, storage, tmp_path, f04_headings(), "notes.pdf").document.markdown
    for identifier, _, note in F04_FOOTNOTES:
        assert f"[^{identifier}]" in markdown, f"note {identifier} lost its reference"
        assert f"[^{identifier}]: {note}" in markdown, f"note {identifier} lost its definition"


def test_note_text_is_not_left_as_plain_small_print(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """The note body must appear once, as a definition — not also as a stray paragraph of
    small type at the foot of the page."""
    markdown = convert(reader, storage, tmp_path, f04_headings(), "notes.pdf").document.markdown
    for identifier, _, note in F04_FOOTNOTES:
        assert markdown.count(note) == 1
        assert f"{identifier}  {note}" not in markdown


def test_an_endnote_is_pulled_forward_into_footnote_form(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """§4: "Endnotes are pulled forward to the same form; the note text travels near its
    reference." The endnote is printed on a Notes page two pages from its reference."""
    identifier, text = F04_ENDNOTE
    markdown = convert(reader, storage, tmp_path, f04_headings(), "notes.pdf").document.markdown
    assert f"[^{identifier}]: {text}" in markdown
    assert f"\n{identifier}  {text}" not in markdown


def test_footnote_output_conforms(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """The validator pairs every reference with a definition document-wide."""
    markdown = convert(reader, storage, tmp_path, f04_headings(), "notes.pdf").document.markdown
    assert check_document(markdown) == []


def test_headings_survive_alongside_notes(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """F04's other half: the structural map still matches the ground-truth hierarchy."""
    result = convert(reader, storage, tmp_path, f04_headings(), "notes.pdf")
    detected = [
        (entry.level, entry.text) for entry in result.document.structural_map if entry.level > 1
    ]
    assert detected[: len(f04_headings().headings)] == list(f04_headings().headings)


# --- §4 resolution rules, as units ----------------------------------------------------


def test_a_reference_with_no_note_anywhere_is_demoted_to_plain_text() -> None:
    """A superscript 2 may be an exponent. Nothing on the page distinguishes it, so the
    decision waits until the whole document is visible — and a reference nothing defines
    was not a reference."""
    assert resolve(["The velocity is v[^2] at that point."]) == [
        "The velocity is v2 at that point."
    ]


def test_a_reference_with_a_note_is_kept() -> None:
    blocks = ["A claim.[^1]", "[^1]: The supporting note."]
    assert resolve(blocks) == blocks


def test_an_unreferenced_numbered_paragraph_is_left_alone() -> None:
    """Promotion requires an outstanding reference, so an ordinary paragraph opening with
    a number — or a numbered list — cannot be swallowed into a footnote definition."""
    blocks = ["Some prose.", "1984 was a difficult year for the firm."]
    assert resolve(blocks) == blocks


def test_promotion_needs_a_matching_outstanding_reference() -> None:
    blocks = ["A claim.[^7]", "7  The endnote text."]
    assert resolve(blocks) == ["A claim.[^7]", "[^7]: The endnote text."]


def test_a_definition_already_in_place_is_not_promoted_twice() -> None:
    blocks = ["A claim.[^1]", "[^1]: The note.", "1  A paragraph starting with one."]
    assert resolve(blocks) == blocks


def test_fragments_may_carry_a_reference_whose_note_lands_later() -> None:
    """§4 gathers definitions at the end of the *section*, and a section spans pages, so
    per-fragment pairing would force extractors to break the contract to satisfy it."""
    assert check_fragment("A claim.[^12]\n") == []


# --- §6 equations ---------------------------------------------------------------------


def test_equation_glyphs_are_kept_verbatim_with_the_marker(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """F17: "Verbatim-plus-``[equation]`` fallback present"."""
    markdown = convert(reader, storage, tmp_path, f17_equation(), "equation.pdf").document.markdown
    assert f"`{F17_EQUATION}` {EQUATION_MARKER}" in markdown


def test_no_latex_is_invented(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """F17's real assertion. §6 permits LaTeX only "where a LaTeX source is recoverable",
    and positioned glyphs never recover one — inventing structure the extractor cannot see
    is the fabrication decision D3 exists to prevent."""
    markdown = convert(reader, storage, tmp_path, f17_equation(), "equation.pdf").document.markdown
    assert "$" not in markdown
    assert not re.search(r"\\[a-zA-Z]+\{", markdown), "LaTeX commands appeared from nowhere"


def test_equation_output_conforms(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    markdown = convert(reader, storage, tmp_path, f17_equation(), "equation.pdf").document.markdown
    assert check_document(markdown) == []


def test_ordinary_prose_is_not_marked_as_an_equation(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    result = convert_pdf(reader, storage, f01_path)
    assert EQUATION_MARKER not in result.document.markdown


def test_a_notes_heading_emptied_by_pull_forward_is_dropped() -> None:
    """A "Notes" heading exists to introduce its notes. Once every note has travelled to
    its reference the heading introduces nothing, and an empty section in the structural
    map is something retrieval trips over.

    The definition lands at the end of the section holding the reference — after the page
    anchor, because the section runs across that page boundary and ends only at the next
    heading. §4 places definitions by section, not by page.
    """
    blocks = ["## Chapter", "A claim.[^7]", "<!-- p.2 -->", "## Notes", "7  The note text."]
    assert resolve(blocks) == [
        "## Chapter",
        "A claim.[^7]",
        "<!-- p.2 -->",
        "[^7]: The note text.",
    ]


def test_a_heading_that_keeps_content_is_never_dropped() -> None:
    """Deleting real structure is the worse error, so only a fully emptied section goes."""
    blocks = ["## Chapter", "A claim.[^7]", "## Notes", "7  The note.", "Further remarks."]
    resolved = resolve(blocks)
    assert "## Notes" in resolved
    assert "Further remarks." in resolved


def test_a_heading_empty_in_the_source_is_left_alone() -> None:
    """Only headings that actually lost a block are candidates for removal."""
    blocks = ["## Chapter", "## Empty In Source", "## Next"]
    assert resolve(blocks) == blocks
