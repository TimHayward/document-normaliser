"""XHTML to contract Markdown (PIPELINE.md §7 step 3).

The mapping §7 fixes: ``h1``–``h6`` per OUTPUT_CONTRACT.md §2, ``p`` to paragraphs,
``table`` to §3, ``ol``/``ul``/``blockquote``/``pre``/``code`` to their GFM forms, ``img``
to the §5 figure marker using alt then figcaption as caption.

EPUB is the easy direction — the structure is *stated* rather than inferred from
typography, so none of the heuristics the PDF path needs apply here. PIPELINE.md §7 says as
much by giving every item status ``ok`` with "no confidence machinery: EPUB text is
authoritative".

Two contract rules do most of the work and are easy to lose sight of:

- §12 forbids hard wrapping, so all inline content collapses to a single line per block.
  Source XHTML is usually pretty-printed, and preserving that would defeat paragraph-level
  chunking exactly as a PDF's physical line breaks would.
- §1 permits no raw HTML, so anything unmapped contributes its text and nothing else.
  Silently emitting an unmapped tag would fail the conformance validator.
"""

from __future__ import annotations

import re
import unicodedata

from bs4 import BeautifulSoup, NavigableString, Tag

from pdfepub2md.extract.tables import Table, render_table

#: §5: images under this many pixels in either declared dimension are decorative and are
#: dropped silently. ASSUMPTION threshold, from the contract.
DECORATIVE_PIXELS = 24

#: Block elements that become their own Markdown block. Anything else is inline or is
#: traversed for its children.
_HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")

_WHITESPACE_RE = re.compile(r"\s+")

#: OUTPUT_CONTRACT.md §2 caps heading depth at 6.
_MAX_LEVEL = 6


def _heading_level(name: str) -> int:
    """Source heading level, demoted by one.

    §2 permits exactly one H1 per document and reserves it for the document title;
    PIPELINE.md §7 says EPUB headings map directly but are "demoted so the document H1
    remains unique". Every spine item in a real book opens with its own ``h1``, so without
    this a three-chapter book emits three H1s.

    Assemble renumbers afterwards to close any gaps, so this only has to be consistent,
    not final.
    """
    return min(int(name[1]) + 1, _MAX_LEVEL)


def collapse(text: str) -> str:
    """NFC, whitespace collapsed to single spaces, trimmed (§12)."""
    return _WHITESPACE_RE.sub(" ", unicodedata.normalize("NFC", text)).strip()


def escape(text: str) -> str:
    """Neutralise characters that would otherwise be read as Markdown syntax.

    Body text from an EPUB is content, not markup: a line legitimately beginning "# 3 of
    the report" must not become an H1, and a pipe inside a sentence must not split a table
    cell. Only the constructs that change block or table structure are escaped, because
    escaping every asterisk would litter ordinary prose with backslashes.
    """
    if text[:1] in ("#", ">", "|"):
        text = "\\" + text
    return text.replace("|", r"\|") if "|" in text else text


class HtmlConverter:
    """Converts one XHTML document to contract Markdown blocks."""

    def __init__(self, suppressed_ids: frozenset[str] = frozenset()) -> None:
        self.suppressed_ids = suppressed_ids
        """Element ids whose content is emitted elsewhere — resolved note bodies, which
        §4 requires be "suppressed at their original location"."""
        self.figure_number = 1

    # --- entry point ---------------------------------------------------------------

    def convert(self, soup: BeautifulSoup) -> list[str]:
        """Markdown blocks for the document body, in order."""
        body = soup.find("body") or soup
        return [block for block in self._blocks(body) if block.strip()]

    # --- block traversal -----------------------------------------------------------

    def _blocks(self, element: Tag) -> list[str]:
        blocks: list[str] = []
        for child in element.children:
            if isinstance(child, NavigableString):
                # Loose text between block elements: real content in sloppy markup.
                text = collapse(str(child))
                if text:
                    blocks.append(escape(text))
                continue
            if isinstance(child, Tag):
                blocks.extend(self._block(child))
        return blocks

    def _block(self, tag: Tag) -> list[str]:
        if self._is_suppressed(tag):
            return []

        name = tag.name.lower()

        if name in _HEADINGS:
            text = self.inline(tag)
            return [f"{'#' * _heading_level(name)} {text}"] if text else []

        if name == "p":
            text = self.inline(tag)
            return [escape(text)] if text else []

        if name == "table":
            return self._table(tag)

        if name in ("ul", "ol"):
            return self._list(tag, ordered=name == "ol")

        if name == "blockquote":
            return [
                "\n".join(f"> {line}" for line in self._blocks(tag) if line.strip())
            ] or []

        if name == "pre":
            return [f"```\n{tag.get_text().rstrip()}\n```"]

        if name in ("img", "image"):
            marker = self._figure(tag)
            return [marker] if marker else []

        if name == "figure":
            return self._figure_element(tag)

        if name in ("br", "hr", "script", "style", "head"):
            return []

        # Any other element — div, section, aside, span used as a block — contributes its
        # children. §1 permits no raw HTML, so the tag itself never survives.
        return self._blocks(tag)

    def _is_suppressed(self, tag: Tag) -> bool:
        identifier = tag.get("id")
        return bool(identifier) and str(identifier) in self.suppressed_ids

    # --- inline --------------------------------------------------------------------

    def inline(self, tag: Tag) -> str:
        """Inline content of *tag* as a single line of Markdown."""
        parts: list[str] = []
        for child in tag.children:
            if isinstance(child, NavigableString):
                parts.append(str(child))
                continue
            if not isinstance(child, Tag):
                continue

            name = child.name.lower()
            if self._is_suppressed(child):
                continue
            if name in ("em", "i"):
                parts.append(f"*{self.inline(child)}*")
            elif name in ("strong", "b"):
                parts.append(f"**{self.inline(child)}**")
            elif name == "code":
                parts.append(f"`{child.get_text()}`")
            elif name in ("img", "image"):
                marker = self._figure(child)
                if marker:
                    parts.append(f" {marker} ")
            elif name == "br":
                parts.append(" ")
            else:
                parts.append(self.inline(child))
        return collapse("".join(parts))

    # --- figures -------------------------------------------------------------------

    def _figure(self, tag: Tag, caption: str | None = None) -> str | None:
        """§5: one line per figure, never an embedded or referenced image file."""
        if self._is_decorative(tag):
            return None
        text = caption or collapse(str(tag.get("alt") or ""))
        number = self.figure_number
        self.figure_number += 1
        return f"[Figure {number}: {text}]" if text else f"[Figure {number}: no caption]"

    def _figure_element(self, tag: Tag) -> list[str]:
        """A ``figure`` wrapper: §7 prefers ``figcaption`` over the image's alt text."""
        image = tag.find(["img", "image"])
        if image is None:
            return self._blocks(tag)
        figcaption = tag.find("figcaption")
        caption = self.inline(figcaption) if figcaption else None
        marker = self._figure(image, caption or None)
        return [marker] if marker else []

    def _is_decorative(self, tag: Tag) -> bool:
        """§5 drops EPUB images under 24 px in either declared dimension.

        Only *declared* dimensions count: the image bytes are never opened, because a
        marker costing a few tokens is not worth decoding every image in a book to place.
        """
        for attribute in ("width", "height"):
            raw = tag.get(attribute)
            if raw is None:
                continue
            try:
                if int(str(raw).strip().removesuffix("px")) < DECORATIVE_PIXELS:
                    return True
            except ValueError:
                continue
        return False

    # --- lists and tables ------------------------------------------------------------

    def _list(self, tag: Tag, ordered: bool) -> list[str]:
        lines: list[str] = []
        for index, item in enumerate(tag.find_all("li", recursive=False), start=1):
            marker = f"{index}." if ordered else "-"
            text = self.inline(item)
            if not text:
                # An li holding only block content: keep the content, lose the bullet
                # rather than emit an empty one.
                nested = [line for line in self._blocks(item) if line.strip()]
                lines.extend(f"{marker} {line}" for line in nested[:1])
                lines.extend(nested[1:])
                continue
            lines.append(f"{marker} {text}")
        return ["\n".join(lines)] if lines else []

    def _table(self, tag: Tag) -> list[str]:
        """§3, reusing the PDF path's renderer so both routes emit identical tables.

        A merged cell is explicit here — ``colspan``/``rowspan`` — rather than inferred
        from ragged columns as it must be in a PDF. Either way it forces the linearised
        fallback, and reusing :func:`~pdfepub2md.extract.tables.render_table` is what keeps
        the two routes from drifting into two dialects of the same contract rule.
        """
        rows: list[tuple[str, ...]] = []
        header: tuple[str, ...] | None = None
        merged = False

        for row in tag.find_all("tr"):
            cells = row.find_all(["th", "td"], recursive=False) or row.find_all(["th", "td"])
            if not cells:
                continue
            if any(
                int(str(cell.get(span, 1)) or 1) > 1
                for cell in cells
                for span in ("colspan", "rowspan")
                if str(cell.get(span, "1")).isdigit()
            ):
                merged = True
            values = tuple(escape(self.inline(cell)) for cell in cells)
            if header is None and all(cell.name.lower() == "th" for cell in cells):
                header = values
            else:
                rows.append(values)

        if not rows:
            return []
        return [render_table(Table(rows=tuple(rows), header=header, merged=merged))]
