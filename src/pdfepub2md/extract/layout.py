"""Reading order for multi-column layouts (OUTPUT_CONTRACT.md §10).

§10 justifies itself in one sentence worth keeping in view: "interleaved column text is
the single most damaging extraction defect for model consumption because it corrupts
sentences, not merely structure." A wrong heading level costs a little retrieval quality;
a sentence spliced from two columns is text that was never written.

The rule, exactly:

- Text blocks are ordered by column assignment then vertical position.
- Column assignment clusters block x-midpoints; two clusters whose gap exceeds 15 per
  cent of page width define a two-column page.
- Blocks spanning more than 70 per cent of width are emitted at their vertical position
  across columns.
- PyMuPDF's ``sort=True`` ordering is the baseline; this clustering pass overrides it
  only when the column test fires.

RISKS.md R5 bounds the promise: one and two column layouts plus full-width interruptions.
Three or more columns, marginalia and heavily designed pages degrade to the baseline
order, and that is explicitly not guaranteed in this version rather than silently
attempted.
"""

from __future__ import annotations

from dataclasses import dataclass

from pdfepub2md.pdf.reader import Block, PageSize

#: §10 thresholds. ASSUMPTION values per the contract, grouped so the calibration sweep
#: can vary them the same way routing thresholds are varied.
COLUMN_GAP_FRACTION = 0.15
FULL_WIDTH_FRACTION = 0.70


@dataclass(frozen=True, slots=True)
class LayoutThresholds:
    column_gap_fraction: float = COLUMN_GAP_FRACTION
    full_width_fraction: float = FULL_WIDTH_FRACTION


DEFAULT_LAYOUT = LayoutThresholds()


@dataclass(frozen=True, slots=True)
class ReadingOrder:
    """Blocks in reading order, plus how that order was arrived at."""

    blocks: tuple[Block, ...]
    columns: int
    """1 when the baseline order was kept, 2 when the clustering pass fired."""

    @property
    def clustered(self) -> bool:
        return self.columns > 1


def order_blocks(
    blocks: tuple[Block, ...],
    page: PageSize,
    thresholds: LayoutThresholds = DEFAULT_LAYOUT,
) -> ReadingOrder:
    """Order *blocks* for reading.

    Returns the baseline order unchanged unless the two-column test fires, which is what
    §10 means by the clustering pass "overriding it only when the column test fires".
    """
    text_blocks = [block for block in blocks if block.is_text and block.lines]
    if len(text_blocks) < 2 or page.width <= 0:
        return ReadingOrder(blocks, columns=1)

    full_width_cut = thresholds.full_width_fraction * page.width
    spanning = [block for block in text_blocks if block.bbox.width > full_width_cut]
    columnar = [block for block in text_blocks if block.bbox.width <= full_width_cut]

    split = _column_split(columnar, page, thresholds)
    if split is None:
        return ReadingOrder(blocks, columns=1)

    ordered = _order_two_columns(columnar, spanning, split)
    non_text = [block for block in blocks if not (block.is_text and block.lines)]
    return ReadingOrder(tuple(ordered + non_text), columns=2)


def _column_split(
    blocks: list[Block], page: PageSize, thresholds: LayoutThresholds
) -> float | None:
    """The x coordinate separating two columns, or None if the page is single-column.

    Clusters block x-midpoints by looking for the largest gap between consecutive
    midpoints. A gap wider than the threshold is a column gutter; anything narrower is
    ordinary variation in where paragraphs happen to start and end.
    """
    if len(blocks) < 2:
        return None

    midpoints = sorted(block.bbox.x_midpoint for block in blocks)
    widest_gap = 0.0
    split = 0.0
    for lower, upper in zip(midpoints, midpoints[1:], strict=False):
        gap = upper - lower
        if gap > widest_gap:
            widest_gap = gap
            split = (lower + upper) / 2

    if widest_gap <= thresholds.column_gap_fraction * page.width:
        return None

    # Both sides must actually hold content. A single outlying block — a page number
    # pushed to the margin, a marginal note — produces a wide gap without the page being
    # two-column, and reordering on that basis would scramble a perfectly good page.
    left = sum(1 for block in blocks if block.bbox.x_midpoint < split)
    if left == 0 or left == len(blocks):
        return None
    return split


def _order_two_columns(
    columnar: list[Block], spanning: list[Block], split: float
) -> list[Block]:
    """Left column then right column, banded by any full-width blocks between them.

    A full-width block is emitted "at its vertical position across columns" (§10), which
    means it also divides the page: column text above it belongs before it, and column
    text below belongs after. Treating it as a mere insertion — without the banding —
    would let a section heading appear after text it introduces.
    """
    ordered: list[Block] = []
    boundaries = sorted(block.bbox.y0 for block in spanning)
    bands: list[tuple[float, float]] = []
    previous = float("-inf")
    for boundary in [*boundaries, float("inf")]:
        bands.append((previous, boundary))
        previous = boundary

    spanning_by_top = {block.bbox.y0: block for block in spanning}
    for index, (top, bottom) in enumerate(bands):
        band = [block for block in columnar if top <= block.bbox.y0 < bottom]
        left = sorted(
            (block for block in band if block.bbox.x_midpoint < split),
            key=lambda block: block.bbox.y0,
        )
        right = sorted(
            (block for block in band if block.bbox.x_midpoint >= split),
            key=lambda block: block.bbox.y0,
        )
        ordered.extend(left)
        ordered.extend(right)
        if index < len(boundaries):
            ordered.append(spanning_by_top[boundaries[index]])
    return ordered
