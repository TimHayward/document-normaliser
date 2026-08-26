"""Table detection and serialisation (OUTPUT_CONTRACT.md §3).

The contract sets a hard bound that shapes this whole module: "anything not confidently a
table is emitted as text, never as a malformed table". A missed table costs a little
structure and the text still reads; a mis-detected one splices unrelated words into rows
and columns that were never there. So detection is deliberately conservative — it fires
only on a grid whose columns line up across every row — and everything else falls through
to ordinary paragraph text.

§3's two output forms:

- Primary: GFM pipe table, header row required, cells flattened to a single line.
- Fallback, when the table will not render as GFM (merged cells, nested tables, more than
  12 columns, block content in cells): a linearised record form, one bullet per row,
  ``Header: value`` pairs separated by ``; ``.

The fallback exists because "beyond that width or with merged structure, alignment
collapses and the linearised form preserves the header-to-value binding that question
answering actually needs, at similar token cost".
"""

from __future__ import annotations

from dataclasses import dataclass

from pdfepub2md.pdf.reader import Block

#: §3 ASSUMPTION: beyond this many columns a pipe table stops aligning usefully.
MAX_PIPE_COLUMNS = 12

#: Span starts within this many points belong to the same column. Wider than the heading
#: size tolerance because cell contents are positioned by the producer, not snapped to a
#: grid, and right-aligned numeric columns vary by a point or two.
COLUMN_TOLERANCE = 3.0

#: Cells whose vertical centres are within this many points share a baseline, and so
#: belong to the same row.
ROW_TOLERANCE = 3.0

MIN_ROWS = 2
MIN_COLUMNS = 2


@dataclass(frozen=True, slots=True)
class Table:
    """A detected grid. ``header`` is None when the source had no header row."""

    rows: tuple[tuple[str, ...], ...]
    header: tuple[str, ...] | None = None
    caption: str | None = None
    merged: bool = False
    """Whether the source declared a merged cell.

    A PDF cannot say so — its text layer records positioned glyphs, so a merge is only
    visible as a row reporting fewer cells than the grid has columns, which
    :attr:`renders_as_pipe_table` already treats as disqualifying. EPUB states it outright
    as ``colspan``/``rowspan``, and carrying the fact is better than manufacturing a ragged
    row to imply it.
    """

    @property
    def column_count(self) -> int:
        return len(self.header) if self.header else max((len(row) for row in self.rows), default=0)

    @property
    def renders_as_pipe_table(self) -> bool:
        """Whether §3's primary form applies.

        §3 lists merged cells, nested tables, more than 12 columns and block content in
        cells as the disqualifying cases. Ragged rows stand in for a merge the source could
        not declare: a merged cell is exactly what makes a row report fewer cells than the
        grid has columns.
        """
        if self.merged:
            return False
        if self.column_count > MAX_PIPE_COLUMNS or self.column_count < MIN_COLUMNS:
            return False
        return all(len(row) == self.column_count for row in self.rows)

    def headers(self) -> tuple[str, ...]:
        """The header row, synthesising ``Col 1 … Col n`` when the source had none (§3)."""
        if self.header is not None:
            return self.header
        return tuple(f"Col {index}" for index in range(1, self.column_count + 1))


@dataclass(frozen=True, slots=True)
class _Cell:
    """One positioned piece of text, before it is assigned to a row and column."""

    x: float
    y: float
    text: str
    bold: bool


def detect_table(block: Block) -> Table | None:
    """Recognise *block* as a table, or return None.

    Rows are recovered from vertical position rather than from line structure. A PDF
    records positioned glyphs, and whether a table row arrives as one line holding three
    spans or as three separate lines sharing a baseline is a choice of the producer, not a
    property of the table — PyMuPDF reports each ``drawString`` call as its own line, so a
    line-based reading sees a nine-line column of fragments where the table has three
    rows of three.

    Detection then requires every row to place text at every detected column position.
    That is strict on purpose: a paragraph whose words happen to align on two lines must
    not become a two-column table, because §3 would rather miss a table than invent one.
    """
    cells = _cells_of(block)
    if not cells:
        return None

    rows_of_cells = _group_into_rows(cells)
    if len(rows_of_cells) < MIN_ROWS:
        return None

    starts = _column_starts(rows_of_cells)
    if len(starts) < MIN_COLUMNS:
        return None

    rows: list[tuple[str, ...]] = []
    for row in rows_of_cells:
        assigned = _assign_columns(row, starts)
        if assigned is None:
            return None
        rows.append(assigned)

    header, body = _split_header(rows_of_cells, rows)
    if not body:
        return None
    return Table(rows=tuple(body), header=header)


def _cells_of(block: Block) -> list[_Cell]:
    """Positioned text from *block*, or empty if positions are unavailable."""
    cells: list[_Cell] = []
    for line in block.lines:
        for span in line.spans:
            if not span.text.strip():
                continue
            box = span.bbox or line.bbox
            if box is None:
                return []
            cells.append(
                _Cell(x=box.x0, y=(box.y0 + box.y1) / 2, text=span.text.strip(), bold=span.bold)
            )
    return cells


def _group_into_rows(cells: list[_Cell]) -> list[list[_Cell]]:
    """Group cells sharing a baseline, top to bottom."""
    rows: list[list[_Cell]] = []
    for cell in sorted(cells, key=lambda item: (item.y, item.x)):
        if rows and abs(rows[-1][0].y - cell.y) <= ROW_TOLERANCE:
            rows[-1].append(cell)
        else:
            rows.append([cell])
    for row in rows:
        row.sort(key=lambda item: item.x)
    return rows


def _column_starts(rows: list[list[_Cell]]) -> list[float]:
    """Column x positions shared by every row.

    Requiring *every* row is what keeps ordinary prose out: successive lines of a
    paragraph rarely start words at the same two x positions, and never at three.
    """
    candidates = sorted({cell.x for cell in rows[0]})
    shared: list[float] = []
    for candidate in candidates:
        if all(
            any(abs(cell.x - candidate) <= COLUMN_TOLERANCE for cell in row) for row in rows[1:]
        ):
            shared.append(candidate)
    return shared


def _assign_columns(row: list[_Cell], starts: list[float]) -> tuple[str, ...] | None:
    """Place each cell in its column, or None if one falls outside them all."""
    buckets: list[list[str]] = [[] for _ in starts]
    for cell in row:
        index = _column_index(cell.x, starts)
        if index is None:
            return None
        buckets[index].append(cell.text)
    return tuple(" ".join(bucket).strip() for bucket in buckets)


def _column_index(position: float, starts: list[float]) -> int | None:
    for index in reversed(range(len(starts))):
        if position >= starts[index] - COLUMN_TOLERANCE:
            return index
    return None


def _split_header(
    rows_of_cells: list[list[_Cell]], rows: list[tuple[str, ...]]
) -> tuple[tuple[str, ...] | None, list[tuple[str, ...]]]:
    """Take the first row as a header only when it is set entirely in bold.

    Nothing else in a text layer distinguishes a header row. When in doubt the row stays
    data and §3 synthesises ``Col 1 … Col n``, which is lossless — whereas promoting a
    data row to a header would silently delete a row of the table.
    """
    first = rows_of_cells[0]
    if first and all(cell.bold for cell in first) and len(rows) > 1:
        return rows[0], rows[1:]
    return None, rows


def render_table(table: Table) -> str:
    """Serialise per §3, choosing the pipe form or the linearised fallback."""
    if table.renders_as_pipe_table:
        return _render_pipe(table)
    return _render_linearised(table)


def _flatten(cell: str) -> str:
    """§3: cell content is flattened to a single line; internal newlines become ``; ``."""
    parts = [part.strip() for part in cell.splitlines() if part.strip()]
    return "; ".join(parts).replace("|", r"\|")


def _render_pipe(table: Table) -> str:
    headers = [_flatten(cell) for cell in table.headers()]
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in table.rows:
        lines.append("| " + " | ".join(_flatten(cell) for cell in row) + " |")
    return "\n".join(lines)


def _render_linearised(table: Table) -> str:
    """§3's record form, one bullet per row, preserving the header-to-value binding."""
    headers = table.headers()
    descriptor = table.caption or f"{len(table.rows)} rows × {table.column_count} cols"
    lines = [f"Table (linearised): {descriptor}"]
    for row in table.rows:
        pairs = [
            f"{_flatten(header)}: {_flatten(value)}"
            for header, value in zip(headers, row, strict=False)
        ]
        lines.append("- " + "; ".join(pairs))
    return "\n".join(lines)
