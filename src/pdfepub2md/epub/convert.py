"""EpubConvert — PIPELINE.md §7, decision D6.

One :class:`~pdfepub2md.schemas.ExtractionResult` per spine item, in spine order. §7 fixes
the status: ``ok`` throughout, "no confidence machinery: EPUB text is authoritative". There
is no OCR and no vision path for EPUB, and ARCHITECTURE.md §8 notes the consequence —
**EPUB content never leaves the system**.

Failure is per item, not per book: §7 makes a malformed container or OPF fatal, but "a
single malformed spine item is skipped with a page-style failure marker and the file
continues". A book with one broken chapter is still worth reading.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from bs4 import BeautifulSoup

from pdfepub2md.epub.container import PARSER, EpubContainer, EpubError, EpubParseError
from pdfepub2md.epub.html import HtmlConverter, escape
from pdfepub2md.epub.notes import NOTES_UNRESOLVED, NoteIndex, build_index
from pdfepub2md.epub.opf import Package, parse_package
from pdfepub2md.extract.footnotes import format_definition
from pdfepub2md.schemas import ExtractionResult, HeadingEvent, PageStatus, ReasonCode, Route

STAGE_NAME = "epub_convert"


@dataclass(frozen=True, slots=True)
class EpubDocument:
    """Everything the assembler needs from one EPUB."""

    results: tuple[ExtractionResult, ...]
    title: str | None
    warnings: tuple[str, ...] = ()

    @property
    def item_count(self) -> int:
        return len(self.results)


def convert_epub(path: Path) -> EpubDocument:
    """Convert one EPUB.

    :raises DrmProtected: REJECTED ``drm_protected`` — raised before any content is read.
    :raises ArchiveBomb: REJECTED ``archive_bomb``.
    :raises EpubParseError: FAILED ``epub_parse_error``.
    """
    with EpubContainer(path) as container:
        package = parse_package(container, container.opf_path)
        notes = build_index(container, package)

        results = tuple(
            _convert_item(container, package, notes, item.item_id, item.href)
            for item in package.spine_items()
        )

    warnings = (NOTES_UNRESOLVED,) if notes.unresolved else ()
    return EpubDocument(results=results, title=package.title, warnings=warnings)


def _convert_item(
    container: EpubContainer,
    package: Package,
    notes: NoteIndex,
    item_id: str,
    href: str,
) -> ExtractionResult:
    """Convert one spine item, degrading to a failure marker rather than raising."""
    unit = {"item_id": item_id, "href": href}
    try:
        soup = BeautifulSoup(container.read_text(href), PARSER)
        converter = HtmlConverter(suppressed_ids=frozenset(notes.for_item(href)))
        _mark_references(soup, notes, href)
        blocks = converter.convert(soup)
    except (EpubError, ValueError) as error:
        del error
        return ExtractionResult(
            unit=unit,
            route=Route.TEXT_LAYER,
            status=PageStatus.FAILED,
            markdown_fragment="",
            failure_reason=ReasonCode.EPUB_PARSE_ERROR,
        )

    # §4: definitions gather after the text that referenced them, so the note travels with
    # its reference through chunking rather than being stranded at the end of the book.
    blocks.extend(
        format_definition(note.identifier, escape(note.text)) for note in notes.notes_in(href)
    )

    return ExtractionResult(
        unit=unit,
        route=Route.TEXT_LAYER,
        status=PageStatus.OK,
        markdown_fragment="\n\n".join(blocks),
        heading_events=_headings(blocks) or None,
    )


def _mark_references(soup: BeautifulSoup, notes: NoteIndex, href: str) -> None:
    """Replace each resolved note link with its GFM reference, in place.

    Done on the tree rather than on the emitted text so the marker lands exactly where the
    link was — inside its sentence, after the word it qualifies — which is what §4's "the
    note text travels near its reference" is protecting.
    """
    for link in soup.find_all("a", href=True):
        note = notes.lookup(href, str(link["href"]))
        if note is not None:
            link.replace_with(f"[^{note.identifier}]")


def _headings(blocks: list[str]) -> list[HeadingEvent]:
    """Heading events from the emitted blocks.

    Read back off the Markdown rather than collected during traversal: the converter is
    the single authority on what became a heading, and deriving the events from its output
    means the two cannot disagree.
    """
    events: list[HeadingEvent] = []
    for block in blocks:
        line = block.split("\n", 1)[0]
        if line.startswith("#"):
            marker, _, text = line.partition(" ")
            if text and set(marker) == {"#"}:
                events.append(HeadingEvent(level=min(len(marker), 6), text=text.strip()))
    return events


def epub_parse_error(message: str) -> EpubParseError:
    return EpubParseError(message)
