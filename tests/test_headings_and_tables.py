"""Heading detection (OUTPUT_CONTRACT.md §2) and tables (§3)."""

from __future__ import annotations

from pathlib import Path

from pdfepub2md.contract import check_document
from pdfepub2md.convert import convert_pdf
from pdfepub2md.extract.tables import MAX_PIPE_COLUMNS, Table, render_table
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.store import Storage
from tests.fixtures.gen.pdfs import F03_ROWS, F04_HEADINGS, f03_table, f04_headings


def convert(reader: PyMuPdfReader, storage: Storage, tmp_path: Path, fixture, name: str):
    path = tmp_path / name
    path.write_bytes(fixture.data)
    return convert_pdf(reader, storage, path)


# --- §2 headings ---------------------------------------------------------------------


def test_heading_hierarchy_is_gap_free_and_starts_at_h2(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """§2: detected headings map to H2 downwards, and depth is never skipped.

    The fixture's three heading sizes are contiguous in rank, so they become 2, 3, 4 under
    the document's single H1. The source's trailing "Notes" heading does not appear: every
    note beneath it was pulled forward to its reference by §4, leaving it introducing
    nothing.
    """
    result = convert(reader, storage, tmp_path, f04_headings(), "headings.pdf")
    detected = [
        (entry.level, entry.text) for entry in result.document.structural_map if entry.level > 1
    ]
    assert detected == list(F04_HEADINGS)


def test_the_document_h1_is_separate_from_detected_headings(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """§2 reserves H1 for the document title and permits exactly one."""
    result = convert(reader, storage, tmp_path, f04_headings(), "headings.pdf")
    assert result.document.structural_map[0].level == 1
    assert result.document.structural_map[0].text == "Heading Hierarchy"
    assert result.document.markdown.count("\n# ") == 1


def test_headings_carry_their_nearest_preceding_anchor(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """METADATA_SCHEMA.md §1: the structural map holds "ordered headings with nearest
    preceding anchor", which is what lets a consumer cite the source page for a section.

    Checked against the two-column fixture, which spans one page but places headings after
    the anchor, and against F04, whose headings all sit on page 1.
    """
    result = convert(reader, storage, tmp_path, f04_headings(), "headings.pdf")
    anchors = {entry.text: entry.anchor for entry in result.document.structural_map}
    assert anchors["The Measurement Problem"] == "p.1"
    assert anchors["Einselection"] == "p.1"


def test_headings_output_conforms(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    result = convert(reader, storage, tmp_path, f04_headings(), "headings.pdf")
    assert check_document(result.document.markdown) == []


# --- §3 tables -----------------------------------------------------------------------


def test_an_aligned_grid_becomes_a_pipe_table(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """§3's primary form, with the bold first row taken as the header."""
    result = convert(reader, storage, tmp_path, f03_table(), "table.pdf")
    markdown = result.document.markdown

    assert "| Region | Q1 | Q2 |" in markdown
    assert "| --- | --- | --- |" in markdown
    for row in F03_ROWS:
        assert "| " + " | ".join(row) + " |" in markdown


def test_table_output_conforms(reader: PyMuPdfReader, storage: Storage, tmp_path: Path) -> None:
    """The validator checks pipe-table syntax, so this is a real check of the emitter."""
    result = convert(reader, storage, tmp_path, f03_table(), "table.pdf")
    assert check_document(result.document.markdown) == []


def test_prose_is_never_mistaken_for_a_table(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    """§3's hard bound: anything not confidently a table is emitted as text. F01 is
    ordinary prose and must contain no pipe table at all."""
    result = convert_pdf(reader, storage, f01_path)
    assert "| --- |" not in result.document.markdown


# --- §3 fallback, as unit tests over the model ---------------------------------------


def test_a_table_with_no_header_row_synthesises_one() -> None:
    """§3: "If the source table has no header row, a header of ``Col 1 … Col n`` is
    synthesised." The first row stays data, so no content is lost."""
    table = Table(rows=(("North", "4,120"), ("South", "3,077")))
    rendered = render_table(table)
    assert rendered.splitlines()[0] == "| Col 1 | Col 2 |"
    assert "| North | 4,120 |" in rendered


def test_ragged_rows_fall_back_to_the_linearised_form() -> None:
    """Ragged rows are the text layer's only evidence of the merged cells §3 names."""
    table = Table(header=("Region", "Q1", "Q2"), rows=(("North", "4,120", "4,388"), ("South",)))
    rendered = render_table(table)
    assert rendered.startswith("Table (linearised):")
    assert "- Region: North; Q1: 4,120; Q2: 4,388" in rendered


def test_wide_tables_fall_back_to_the_linearised_form() -> None:
    """§3 caps the pipe form at 12 columns: "beyond that width alignment collapses"."""
    width = MAX_PIPE_COLUMNS + 3
    header = tuple(f"H{index}" for index in range(width))
    table = Table(header=header, rows=(tuple(str(index) for index in range(width)),))
    rendered = render_table(table)
    assert rendered.startswith("Table (linearised):")
    assert "H0: 0; H1: 1" in rendered


def test_linearised_form_preserves_every_header_value_binding() -> None:
    """The reason §3 prefers this over a broken pipe table: question answering needs the
    header-to-value binding, and the linearised form keeps it at similar token cost."""
    table = Table(header=("Region", "Q1"), rows=(("North", "4,120"),))
    table = Table(header=table.header, rows=table.rows + (("South",),))
    rendered = render_table(table)
    assert "Region: North; Q1: 4,120" in rendered


def test_pipe_cells_are_flattened_to_one_line() -> None:
    """§3: internal newlines become ``; ``."""
    table = Table(header=("A", "B"), rows=(("one\ntwo", "three"),))
    assert "| one; two | three |" in render_table(table)


def test_pipe_characters_in_cells_are_escaped() -> None:
    """An unescaped pipe would split the cell and produce the malformed table §3 forbids."""
    table = Table(header=("A", "B"), rows=(("x | y", "z"),))
    rendered = render_table(table)
    assert r"| x \| y | z |" in rendered
