"""TextExtract — the text_layer route (PIPELINE.md §4).

Serialises one page's blocks into a contract Markdown fragment. §4 fixes the status:
``ok``, "confidence 1.0 by definition of the route" — the text layer either decoded or
the page would have been routed to OCR by PageRoute.

The fragment carries no anchor. INTERFACES.md §4 gives anchor formatting a single owner
in Assemble, and :func:`pdfepub2md.contract.check_fragment` enforces it.

Errors are per page: §4 classes an extraction exception ``deterministic``, marks that page
FAILED with ``text_extract_error``, and the file continues. One unreadable page must not
cost the other two hundred.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from pdfepub2md.contract.rules import ILLEGIBLE
from pdfepub2md.extract.footnotes import (
    format_definition,
    is_note_block,
    render_line,
    split_definitions,
)
from pdfepub2md.extract.headings import HeadingScale
from pdfepub2md.extract.layout import DEFAULT_LAYOUT, LayoutThresholds, order_blocks
from pdfepub2md.extract.tables import detect_table, render_table
from pdfepub2md.pdf.reader import Block, BlockType, PageSize
from pdfepub2md.schemas import ExtractionResult, HeadingEvent, PageStatus, ReasonCode, Route

STAGE_NAME = "text_extract"

#: §5 ASSUMPTION: PDF image blocks under 1 per cent of page area are decorative and are
#: dropped silently. Rules, bullets and hairline separators are the usual occupants.
DECORATIVE_AREA_FRACTION = 0.01

#: §6: glyph text that could not be recovered as LaTeX is kept verbatim with this marker.
EQUATION_MARKER = "[equation]"

#: Marks a hyphen that existed only because the typesetter broke a line there. Carried
#: through the fragment and resolved by :mod:`pdfepub2md.assemble.postprocess`.
SOFT_HYPHEN = "­"

_WHITESPACE_RE = re.compile(r"[ \t ]+")
_EQUATION_HINT_RE = re.compile(r"[∫∑∏√±≈≠≤≥∞∂∇⟨⟩]|[a-zA-Z]\s*=\s*[^\s]")


@dataclass(frozen=True, slots=True)
class PageContent:
    """A page's serialised fragment and the headings found in it."""

    markdown: str
    headings: tuple[HeadingEvent, ...]
    figure_count: int
    note_ids: frozenset[str] = frozenset()
    """Note numbers this page defined, for the document-level resolution pass."""


def extract_page(
    page_no: int,
    blocks: tuple[Block, ...],
    page: PageSize,
    scale: HeadingScale,
    layout: LayoutThresholds = DEFAULT_LAYOUT,
    figure_start: int = 1,
) -> ExtractionResult:
    """Extract one page. Never raises: a failure becomes a FAILED page result."""
    try:
        content = serialise_page(blocks, page, scale, layout, figure_start)
    except Exception:  # noqa: BLE001 - §4 requires the file to continue past a bad page
        return ExtractionResult(
            unit={"page": page_no},
            route=Route.TEXT_LAYER,
            status=PageStatus.FAILED,
            markdown_fragment="",
            failure_reason=ReasonCode.TEXT_EXTRACT_ERROR,
        )

    return ExtractionResult(
        unit={"page": page_no},
        route=Route.TEXT_LAYER,
        status=PageStatus.OK,
        markdown_fragment=content.markdown,
        heading_events=list(content.headings) or None,
    )


def serialise_page(
    blocks: tuple[Block, ...],
    page: PageSize,
    scale: HeadingScale,
    layout: LayoutThresholds = DEFAULT_LAYOUT,
    figure_start: int = 1,
) -> PageContent:
    """Turn ordered blocks into contract Markdown."""
    ordering = order_blocks(blocks, page, layout)
    pieces: list[str] = []
    headings: list[HeadingEvent] = []
    figure_number = figure_start

    # §4: note definitions are pulled out first so they are not serialised twice — once
    # as the small print at the foot of the page and again as a GFM definition.
    note_blocks = [
        block
        for block in ordering.blocks
        if block.is_text and is_note_block(block, page, scale.body_size)
    ]
    definitions = [pair for block in note_blocks for pair in split_definitions(block)]
    note_ids = {block_id for block_id, _ in definitions}

    for block in ordering.blocks:
        if block in note_blocks:
            continue
        if block.type is BlockType.IMAGE:
            if _is_decorative(block, page):
                continue
            pieces.append(f"[Figure {figure_number}: no caption]")
            figure_number += 1
            continue

        if not block.lines:
            continue

        table = detect_table(block)
        if table is not None:
            pieces.append(render_table(table))
            continue

        pieces.extend(_serialise_text_block(block, scale, headings))

    # §4 gathers definitions after the text that references them, so the note travels with
    # its reference through chunking rather than being stranded at the foot of the file.
    pieces.extend(format_definition(identifier, text) for identifier, text in definitions)

    markdown = "\n\n".join(piece for piece in pieces if piece.strip())
    return PageContent(
        markdown=markdown,
        headings=tuple(headings),
        figure_count=figure_number - figure_start,
        note_ids=frozenset(note_ids),
    )


def _is_decorative(block: Block, page: PageSize) -> bool:
    if page.area <= 0:
        return False
    return block.bbox.area / page.area < DECORATIVE_AREA_FRACTION


def _serialise_text_block(
    block: Block, scale: HeadingScale, headings: list[HeadingEvent]
) -> list[str]:
    """Split a block into headings and paragraphs.

    Consecutive non-heading lines join into one paragraph on a single line, because §12
    forbids hard wrapping: "hard wraps insert linebreak tokens mid-sentence and defeat
    paragraph-level chunking". The physical line breaks in the PDF are an artefact of
    typesetting, not of the text.
    """
    pieces: list[str] = []
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            pieces.append(_finish_paragraph(_join_wrapped_lines(paragraph)))
            paragraph.clear()

    for index, line in enumerate(block.lines):
        text = _normalise(render_line(line))
        if not text:
            continue

        level = scale.level_for(line, is_block_start=index == 0)
        if level is not None:
            flush()
            headings.append(HeadingEvent(level=level, text=text))
            pieces.append(f"{'#' * level} {text}")
            continue

        paragraph.append(text)

    flush()
    return pieces


def _join_wrapped_lines(lines: list[str]) -> str:
    """Undo the typesetter's line wrapping, preserving evidence of split words.

    §12 requires one paragraph per line, so the physical wrap has to go. But §8's
    de-hyphenation needs whole-document statistics — "the joined word appears elsewhere in
    the document unhyphenated" — which are not available until Assemble has seen every
    page. Discarding the wrap here would destroy the very evidence that rule acts on, and
    joining the halves unconditionally would invent words.

    So a hyphen at a wrap point becomes U+00AD SOFT HYPHEN, whose Unicode meaning is
    exactly "a hyphen inserted because the line broke here". Assemble resolves every one
    of them, and :func:`pdfepub2md.assemble.emit.render` refuses to write a document that
    still contains any.
    """
    joined = ""
    for line in lines:
        if not joined:
            joined = line
        elif joined.endswith("-"):
            joined = joined[:-1] + SOFT_HYPHEN + line
        else:
            joined = f"{joined} {line}"
    return joined


def _finish_paragraph(text: str) -> str:
    """Apply the §6 equation fallback to a completed paragraph.

    §6 prefers LaTeX where "a LaTeX source is recoverable". Nothing in a PDF text layer
    recovers one — the glyphs are positioned, not marked up — so this route always takes
    the documented fallback and keeps the glyph text verbatim. Inventing LaTeX from
    positioned glyphs is exactly the fabrication D3 exists to prevent, and F17 asserts it
    does not happen.
    """
    if _EQUATION_HINT_RE.search(text) and len(text) <= 120:
        return f"`{text}` {EQUATION_MARKER}"
    return text


def _normalise(text: str) -> str:
    """Contract §12 whitespace, plus NFC.

    The illegible marker is never produced here — it belongs to the vision route (§9) —
    but a source document containing the literal token must not be able to forge one, so
    it is neutralised on the way in.
    """
    normalised = unicodedata.normalize("NFC", text)
    normalised = normalised.replace(ILLEGIBLE, "")
    return _WHITESPACE_RE.sub(" ", normalised).strip()
