"""Heading detection for PDFs (OUTPUT_CONTRACT.md §2).

§2: "a text line whose font size is at least 1.2 times the document's modal body size, or
bold at modal size beginning a block, ranked into levels by descending size."

Both halves are document-scoped — the modal body size and the set of heading sizes are
properties of the whole document, not of one page — so detection runs in two phases: a
document-wide :func:`measure` pass, then per-page classification against that measurement.
Doing it per page would rank a chapter-opening page's body text as headings simply because
nothing smaller appears on it.

RISKS.md R10 records the limit: documents that signal structure by position or colour
alone produce a flat hierarchy. The failure mode is fewer headings, never wrong text, and
the sidecar's structural map makes it observable.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from pdfepub2md.pdf.reader import Block, Line

#: §2 ASSUMPTION multiplier, calibrated per TEST_STRATEGY.md.
HEADING_SIZE_MULTIPLIER = 1.2

#: Sizes within this many points are the same size. PDF producers emit 11.0 and 10.999998
#: for the same run of text, and without rounding each would rank as its own level.
SIZE_TOLERANCE = 0.25

#: §2 maps detected headings to "H2 downwards", H1 being reserved for the document title.
FIRST_HEADING_LEVEL = 2
MAX_HEADING_LEVEL = 6


@dataclass(frozen=True, slots=True)
class HeadingScale:
    """Document-wide measurements that turn a line into a heading level."""

    body_size: float
    levels: dict[float, int] = field(default_factory=dict)
    """Rounded font size to heading level, largest size at level 2."""

    bold_level: int | None = None
    """Level for bold-at-body-size headings, which rank below every larger size."""

    def level_for(self, line: Line, is_block_start: bool) -> int | None:
        """The heading level for *line*, or None if it is body text."""
        size = _round(line.max_size)
        if size in self.levels:
            return self.levels[size]
        if (
            self.bold_level is not None
            and is_block_start
            and size == _round(self.body_size)
            and _is_bold(line)
        ):
            return self.bold_level
        return None


def measure(pages: list[tuple[Block, ...]]) -> HeadingScale:
    """Derive the heading scale from every text line in the document.

    The modal body size is weighted by character count rather than by line count: a
    document with many short headings and few long paragraphs would otherwise elect a
    heading size as its body size and detect nothing at all.
    """
    weights: Counter[float] = Counter()
    for blocks in pages:
        for block in blocks:
            for line in block.lines:
                text = line.text.strip()
                if text:
                    weights[_round(line.max_size)] += len(text)

    if not weights:
        return HeadingScale(body_size=0.0)

    body_size = weights.most_common(1)[0][0]
    threshold = body_size * HEADING_SIZE_MULTIPLIER

    heading_sizes = sorted((size for size in weights if size >= threshold), reverse=True)
    levels = {
        size: min(FIRST_HEADING_LEVEL + index, MAX_HEADING_LEVEL)
        for index, size in enumerate(heading_sizes)
    }

    bold_level = _bold_level(pages, body_size, len(heading_sizes))
    return HeadingScale(body_size=body_size, levels=levels, bold_level=bold_level)


def _bold_level(pages: list[tuple[Block, ...]], body_size: float, size_count: int) -> int | None:
    """The level for bold-at-body-size headings, if the document uses any.

    Ranked below every larger size, per §2's "ranked into levels by descending size":
    bold text at body size is the least emphatic heading signal a document can give.
    Returning None when the document has no such headings keeps the level numbering
    tight, so a document using only sizes does not leave a gap where bold would sit.
    """
    for blocks in pages:
        for block in blocks:
            if block.lines and _is_bold(block.lines[0]):
                line = block.lines[0]
                if _round(line.max_size) == _round(body_size) and line.text.strip():
                    return min(FIRST_HEADING_LEVEL + size_count, MAX_HEADING_LEVEL)
    return None


def _is_bold(line: Line) -> bool:
    spans = [span for span in line.spans if span.text.strip()]
    return bool(spans) and all(span.bold for span in spans)


def _round(size: float) -> float:
    return round(size / SIZE_TOLERANCE) * SIZE_TOLERANCE
