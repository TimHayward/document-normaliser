"""Footnotes and endnotes for the text-layer route (OUTPUT_CONTRACT.md §4).

§4: "GFM footnote syntax: inline ``[^12]``, definitions gathered at the end of the section
in which the last reference occurs. Endnotes are pulled forward to the same form; the note
text travels near its reference." The justification is retrieval: "chunkers that split long
documents keep note and reference together, which raw endnote placement defeats."

A PDF has no note markup, so both halves are recovered from typography:

- A **reference** is a superscript digit run. The superscript flag is the discriminating
  signal — plain digits in running text are page numbers, quantities, years.
- A **definition** is a block of smaller-than-body type near the foot of the page whose
  first line begins with a digit.

Neither signal is conclusive alone, so nothing is committed here. This module marks
candidates; :func:`pdfepub2md.assemble.footnotes.resolve` decides document-wide which
survive, and demotes any reference it cannot pair back to plain text. That two-phase shape
is what lets an exponent like x² and a genuine reference be told apart at all: the
difference is only visible once you know whether a matching note exists anywhere.
"""

from __future__ import annotations

import re

from pdfepub2md.pdf.reader import Block, Line, PageSize

#: Notes sit in the bottom band of the page. Generous, because note blocks grow upward as
#: they lengthen and a page with several notes can carry them well above the margin.
NOTE_BAND_FRACTION = 0.70

#: A note is set smaller than body text. Requiring a clear margin avoids treating an
#: ordinary trailing paragraph as a note.
NOTE_SIZE_RATIO = 0.95

_MARKER_RE = re.compile(r"^\s*(\d{1,3})\s*[.)]?\s+(.*)$", re.S)
_DIGITS_RE = re.compile(r"^\s*(\d{1,3})\s*$")


def reference_ids(line: Line) -> list[str]:
    """Note numbers referenced by superscript spans in *line*."""
    return [
        match.group(1)
        for span in line.spans
        if span.superscript
        for match in [_DIGITS_RE.match(span.text)]
        if match
    ]


def render_line(line: Line) -> str:
    """Line text with superscript digit runs rewritten as GFM references.

    Emitted optimistically: a reference that turns out to have no definition anywhere in
    the document is demoted again during assembly, so being wrong here is recoverable and
    being silent would not be.
    """
    parts: list[str] = []
    for span in line.spans:
        match = _DIGITS_RE.match(span.text) if span.superscript else None
        parts.append(f"[^{match.group(1)}]" if match else span.text)
    return "".join(parts)


def is_note_block(block: Block, page: PageSize, body_size: float) -> bool:
    """Whether *block* looks like a note definition at the foot of the page."""
    if not block.lines or page.height <= 0:
        return False
    if block.bbox.y0 < NOTE_BAND_FRACTION * page.height:
        return False

    sizes = [line.max_size for line in block.lines if line.text.strip()]
    if not sizes or max(sizes) >= body_size * NOTE_SIZE_RATIO:
        return False

    return _MARKER_RE.match(block.lines[0].text) is not None


def split_definitions(block: Block) -> list[tuple[str, str]]:
    """Split a note block into ``(id, text)`` pairs.

    Several notes commonly share one block, each starting a new line with its number. A
    line that does not start with a number continues the note above it, since note text
    wraps like any other.
    """
    definitions: list[tuple[str, str]] = []
    for line in block.lines:
        text = line.text.strip()
        if not text:
            continue
        match = _MARKER_RE.match(text)
        if match:
            definitions.append((match.group(1), match.group(2).strip()))
        elif definitions:
            identifier, body = definitions[-1]
            definitions[-1] = (identifier, f"{body} {text}".strip())
    return definitions


def format_definition(identifier: str, text: str) -> str:
    return f"[^{identifier}]: {text}"
