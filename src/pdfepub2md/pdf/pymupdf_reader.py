"""The PyMuPDF implementation of :class:`~pdfepub2md.pdf.reader.PdfReader`.

**This is the only module in the repository permitted to import PyMuPDF.** A ruff
``banned-api`` rule enforces it everywhere else and :mod:`tests.test_seam` checks the
tree as a backstop. RISKS.md R1 escalates PyMuPDF's AGPL-or-commercial licensing as a
blocker on public deployment; the whole point of the seam is that resolving R1 against
PyMuPDF means rewriting this file and nothing else.

Every PyMuPDF behaviour relied on below was verified during framework preparation and is
listed in ARCHITECTURE.md §5: ``get_text`` in text and dict modes, ``sort=True`` reading
order, the block ``type`` field separating text (0) from image (1), ``get_pixmap(dpi=N)``,
``is_encrypted`` and ``needs_pass``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pymupdf

from pdfepub2md.pdf.reader import (
    BBox,
    Block,
    BlockType,
    DocumentHandle,
    Encrypted,
    Line,
    PageSize,
    ParseError,
    Span,
)

#: ARCHITECTURE.md §5 verified the block ``type`` field separates text from image blocks.
_TEXT_BLOCK = 0
_IMAGE_BLOCK = 1


class PyMuPdfReader:
    """PdfReader over PyMuPDF."""

    def __init__(self) -> None:
        self.tool_version = f"pymupdf {pymupdf.__version__}"

    @property
    def library_version(self) -> str:
        """Bare version string for the sidecar's ``tool_versions.pymupdf``."""
        return str(pymupdf.__version__)

    # --- lifecycle ---------------------------------------------------------------

    def open(self, path: Path, password: str | None = None) -> DocumentHandle:
        """Open *path*, authenticating if it is encrypted.

        PIPELINE.md §2: "If ``is_encrypted`` and no supplied password authenticates,
        FileRecord → REJECTED (``encrypted_no_password``)". An empty-string password is
        treated as no password, because PyMuPDF authenticates trivially against it.
        """
        try:
            document = pymupdf.open(path)
        except Exception as error:  # noqa: BLE001 - any open failure is a parse failure
            raise ParseError(f"cannot open {path.name}: {error}") from error

        if document.needs_pass:
            if not password or not document.authenticate(password):
                document.close()
                raise Encrypted(f"{path.name} requires a password")
        return document

    def close(self, doc: DocumentHandle) -> None:
        doc.close()  # type: ignore[attr-defined]

    # --- geometry and metadata ---------------------------------------------------

    def page_count(self, doc: DocumentHandle) -> int:
        return int(doc.page_count)  # type: ignore[attr-defined]

    def page_size(self, doc: DocumentHandle, page_no: int) -> PageSize:
        rect = self._page(doc, page_no).rect
        return PageSize(width=float(rect.width), height=float(rect.height))

    def metadata(self, doc: DocumentHandle) -> dict[str, Any]:
        return dict(doc.metadata or {})  # type: ignore[attr-defined]

    # --- text and signals --------------------------------------------------------

    def page_text(self, doc: DocumentHandle, page_no: int) -> str:
        return str(self._page(doc, page_no).get_text("text"))

    def page_image_coverage(self, doc: DocumentHandle, page_no: int) -> float:
        """Summed image-block area over page area, clamped to 1 (PIPELINE.md §2).

        Overlapping image blocks would otherwise push the sum past the page area, which
        is why §2 specifies the clamp rather than trusting the ratio.
        """
        page = self._page(doc, page_no)
        page_area = float(page.rect.width) * float(page.rect.height)
        if page_area <= 0:
            return 0.0

        covered = 0.0
        for block in self._raw_blocks(page):
            if block.get("type") == _IMAGE_BLOCK:
                covered += _bbox(block["bbox"]).area
        return min(1.0, covered / page_area)

    def page_blocks(self, doc: DocumentHandle, page_no: int) -> tuple[Block, ...]:
        """Blocks in PyMuPDF's ``sort=True`` reading order.

        OUTPUT_CONTRACT.md §10 makes that ordering "the baseline", overridden by the
        column-clustering pass only when the two-column test fires.
        """
        page = self._page(doc, page_no)
        blocks: list[Block] = []
        for raw in self._raw_blocks(page, sort=True):
            bbox = _bbox(raw["bbox"])
            if raw.get("type") == _IMAGE_BLOCK:
                blocks.append(Block(type=BlockType.IMAGE, bbox=bbox))
                continue
            if raw.get("type") != _TEXT_BLOCK:
                continue
            blocks.append(Block(type=BlockType.TEXT, bbox=bbox, lines=_lines(raw)))
        return tuple(blocks)

    def render_png(self, doc: DocumentHandle, page_no: int, dpi: int) -> bytes:
        """Rasterise a page. PIPELINE.md §5 renders at 300 dpi for the OCR route."""
        pixmap = self._page(doc, page_no).get_pixmap(dpi=dpi)
        return bytes(pixmap.tobytes("png"))

    # --- internals ---------------------------------------------------------------

    def _page(self, doc: DocumentHandle, page_no: int) -> Any:
        """Page *page_no*, 1-based.

        Page numbers are 1-based throughout the framework — PageSignals, RouteDecision,
        anchors and sidecar entries all use physical page numbers starting at 1 — while
        PyMuPDF indexes from 0. Converting in exactly one place keeps the off-by-one out
        of every caller.
        """
        try:
            return doc[page_no - 1]  # type: ignore[index]
        except Exception as error:  # noqa: BLE001
            raise ParseError(f"cannot read page {page_no}: {error}") from error

    @staticmethod
    def _raw_blocks(page: Any, sort: bool = False) -> list[dict[str, Any]]:
        try:
            return list(page.get_text("dict", sort=sort)["blocks"])
        except Exception as error:  # noqa: BLE001
            raise ParseError(f"cannot read blocks: {error}") from error


def _bbox(raw: Any) -> BBox:
    x0, y0, x1, y1 = (float(value) for value in raw)
    return BBox(x0=x0, y0=y0, x1=x1, y1=y1)


def _lines(raw_block: dict[str, Any]) -> tuple[Line, ...]:
    lines: list[Line] = []
    for raw_line in raw_block.get("lines", ()):
        spans = tuple(
            Span(
                text=str(raw_span.get("text", "")),
                size=float(raw_span.get("size", 0.0)),
                flags=int(raw_span.get("flags", 0)),
                bbox=_bbox(raw_span["bbox"]) if "bbox" in raw_span else None,
            )
            for raw_span in raw_line.get("spans", ())
        )
        lines.append(Line(spans=spans, bbox=_bbox(raw_line["bbox"])))
    return tuple(lines)
