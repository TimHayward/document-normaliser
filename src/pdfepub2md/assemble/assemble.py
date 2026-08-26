"""Assemble — PIPELINE.md §8.

Merges page results in order, inserts anchors, applies the whole-document post-processing
of OUTPUT_CONTRACT.md §8, normalises the heading hierarchy and builds the structural map.

This stage is the single owner of two things, and both matter:

- **Anchors.** INTERFACES.md §4: "The fragment excludes the unit anchor; Assemble inserts
  anchors so anchor formatting has a single owner."
- **Heading levels.** §2 requires exactly one H1 and a gap-free hierarchy. An extractor
  sees one page and cannot know either.

PIPELINE.md §8 expects no errors here beyond programming defects; any exception maps the
file to FAILED ``assemble_error``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pdfepub2md import APPLICATION
from pdfepub2md.assemble.footnotes import resolve as resolve_footnotes
from pdfepub2md.assemble.postprocess import (
    build_vocabulary,
    dehyphenate,
    find_furniture,
    strip_furniture,
)
from pdfepub2md.contract.rules import failure_marker, item_anchor, page_anchor, status_flag
from pdfepub2md.schemas import (
    AssembledDocument,
    ExtractionResult,
    FrontMatter,
    ItemUnit,
    PageStatus,
    Route,
    StructuralEntry,
)

STAGE_NAME = "assemble"

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")


@dataclass(frozen=True, slots=True)
class DocumentIdentity:
    """What §11 front matter needs, gathered before assembly."""

    title: str
    source: str
    sha256: str
    pages: int | None = None


def assemble(
    results: list[ExtractionResult],
    identity: DocumentIdentity,
    wordlist: frozenset[str] = frozenset(),
) -> AssembledDocument:
    """Build the complete document from ordered per-unit results."""
    page_blocks = [_fragment_blocks(result) for result in results]

    furniture = find_furniture(page_blocks)
    stripped = [strip_furniture(blocks, furniture) for blocks in page_blocks]

    vocabulary = build_vocabulary(["\n".join(lines) for lines in stripped], wordlist)

    body: list[str] = []
    structural_map: list[StructuralEntry] = []
    for result, blocks in zip(results, stripped, strict=True):
        anchor = _anchor_for(result)
        body.append(anchor)

        if result.status is PageStatus.FAILED:
            # §9: a failed page emits exactly the failure marker and nothing else.
            body.append(failure_marker(_page_number(result), _reason(result)))
            continue

        if result.status in (PageStatus.LOW_CONFIDENCE, PageStatus.SUSPECT):
            body.append(status_flag(result.route.value, result.status.value))

        for block in blocks:
            body.append(dehyphenate(block, vocabulary))

    body = resolve_footnotes(body)
    levelled, structural_map = _normalise_headings(body, identity.title)
    markdown = _render(levelled, identity)

    return AssembledDocument(
        markdown=markdown,
        front_matter=FrontMatter(
            title=identity.title,
            source=identity.source,
            sha256=identity.sha256,
            pages=identity.pages,
            generator=APPLICATION,
        ),
        structural_map=structural_map,
    )


def _fragment_blocks(result: ExtractionResult) -> list[str]:
    """Split a fragment into blocks, keeping multi-line blocks whole.

    Extractors separate blocks with a blank line. Splitting on single newlines instead
    would take a pipe table apart and let :func:`_interleave` insert blank lines between
    its rows — the delimiter row would no longer sit under its header, and §3's syntax
    rule would fail on output the extractor had got right.
    """
    parts = result.markdown_fragment.split("\n\n")
    return [part.strip("\n") for part in parts if part.strip()]


def _anchor_for(result: ExtractionResult) -> str:
    if isinstance(result.unit, ItemUnit):
        return item_anchor(result.unit.href)
    return page_anchor(result.unit.page)


def _page_number(result: ExtractionResult) -> int:
    return 0 if isinstance(result.unit, ItemUnit) else result.unit.page


def _reason(result: ExtractionResult) -> str:
    return result.failure_reason.value if result.failure_reason else "unknown"


def _normalise_headings(
    body: list[str], title: str
) -> tuple[list[str], list[StructuralEntry]]:
    """Enforce one H1 and a gap-free hierarchy, and record the structural map.

    §2: "Depth is never skipped: a jump from H2 to H4 in the source is emitted as H2 then
    H3." Detected headings arrive at whatever level the font sizes implied, and sizes used
    on one page may be absent from another, so the levels are renumbered against the depth
    actually reached rather than trusted as given.

    The document H1 is emitted once at the top; any detected H1 is demoted, since §2
    permits exactly one and reserves it for the document title.
    """
    output = [f"# {title}"]
    structural_map = [StructuralEntry(level=1, text=title, anchor=_first_anchor(body))]
    stack: list[int] = []

    current_anchor = structural_map[0].anchor
    for line in body:
        if _is_anchor(line):
            current_anchor = _anchor_label(line)
            output.append(line)
            continue

        match = _HEADING_RE.match(line)
        if match is None:
            output.append(line)
            continue

        detected, text = len(match.group(1)), match.group(2).strip()
        detected = max(detected, 2)

        while stack and stack[-1] >= detected:
            stack.pop()
        level = min(len(stack) + 2, 6)
        stack.append(detected)

        output.append(f"{'#' * level} {text}")
        structural_map.append(StructuralEntry(level=level, text=text, anchor=current_anchor))

    return output, structural_map


def _is_anchor(line: str) -> bool:
    return line.startswith("<!-- p.") or line.startswith("<!-- item: ")


def _anchor_label(line: str) -> str:
    """``<!-- p.14 -->`` becomes ``p.14``, the form METADATA_SCHEMA.md §3 shows."""
    return line.removeprefix("<!--").removesuffix("-->").strip()


def _first_anchor(body: list[str]) -> str:
    for line in body:
        if _is_anchor(line):
            return _anchor_label(line)
    return "p.1"


def _render(blocks: list[str], identity: DocumentIdentity) -> str:
    """Join blocks with a single blank line and prepend front matter (§11, §12)."""
    front_matter = [
        "---",
        f'title: "{_escape(identity.title)}"',
        f'source: "{_escape(identity.source)}"',
        f'sha256: "{identity.sha256}"',
    ]
    if identity.pages is not None:
        front_matter.append(f"pages: {identity.pages}")
    front_matter.append(f'generator: "{APPLICATION}"')
    front_matter.append("---")

    return "\n".join([*front_matter, "", *_interleave(blocks), ""])


def _interleave(blocks: list[str]) -> list[str]:
    """One blank line between blocks (§12), and none doubled up.

    Blocks, not lines: a table is a single block whose internal newlines must survive.
    """
    output: list[str] = []
    for block in blocks:
        if output:
            output.append("")
        output.append(block)
    return output


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def route_of(result: ExtractionResult) -> Route:
    return result.route
