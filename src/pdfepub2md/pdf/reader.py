"""The PdfReader seam (INTERFACES.md §7).

§7: "The only interface PyMuPDF may be called through, so RISKS.md R1 can be resolved by
swapping one module." R1 escalates PyMuPDF's AGPL-or-commercial licensing as a blocker on
public deployment; confining it here is what keeps the resolution cheap. A ruff
``banned-api`` rule and :mod:`tests.test_seam` enforce that nothing else imports it.

The method list in §7 is given as typed pseudocode. Three additions are made here, each
because a documented contract rule cannot be implemented without it:

``page_size``
    OUTPUT_CONTRACT.md §10 assigns columns by comparing gaps against "15 per cent of page
    width" and treats blocks spanning "more than 70 per cent of width" as full-width.
    Both need the page box. Inferring it from block extents would be wrong precisely on
    the pages that matter — a page whose blocks occupy one column would appear narrow.

``metadata``
    §2 takes the document H1 "from document metadata title" before falling back to
    detected text or the filename stem.

``page_text`` / ``page_image_coverage``
    The raw inputs to :func:`pdfepub2md.pdf.signals.signals_for`. Keeping the
    arithmetic outside the reader means the routing maths is testable with no PDF at all,
    and stays identical across any future reader implementation.

One §7 method is decomposed rather than implemented here. ``page_signals`` is not a
reader method because it needs a reference vocabulary, and a PDF-access seam has no
business owning one: the wordlist is a licensed data asset with its own provenance
(RISKS.md R8), and requiring every future reader implementation to carry it would make
the swap R1 anticipates harder rather than easier. It lives in
:func:`pdfepub2md.pdf.signals.page_signals`, a free function over this seam, so PyMuPDF
is still reached only through these methods and a second reader implementation inherits
identical routing behaviour instead of re-deriving it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

#: PyMuPDF span flag bit for bold. The ``flags`` field itself is verified present
#: (ARCHITECTURE.md §5); the bit's meaning is [unverified] and is isolated here so a
#: correction touches one constant. The fallback if it proves wrong is size-only heading
#: detection, which OUTPUT_CONTRACT.md §2 already offers as its primary rule.
BOLD_FLAG = 1 << 4

#: PyMuPDF span flag bit for superscript, verified against a generated fixture: a marker
#: drawn smaller and raised off the baseline comes back with this bit set. It is the only
#: reliable signal that a digit run is a footnote reference rather than part of the text.
SUPERSCRIPT_FLAG = 1 << 0


class DocumentHandle(Protocol):
    """Opaque handle returned by :meth:`PdfReader.open`.

    Deliberately unconstrained: it is whatever the implementation needs, and no caller
    may inspect it. That is the property that makes the implementation swappable.
    """


class PdfError(Exception):
    """Base for reader failures."""


class Encrypted(PdfError):
    """The document needs a password that was not supplied, or the password failed.

    PIPELINE.md §2 maps this to FileRecord REJECTED with ``encrypted_no_password``.
    """


class ParseError(PdfError):
    """The document could not be opened or read.

    PIPELINE.md §2 classes this ``deterministic`` — never retried — and maps it to
    FileRecord FAILED with ``pdf_parse_error``.
    """


class BlockType(StrEnum):
    TEXT = "text"
    IMAGE = "image"


@dataclass(frozen=True, slots=True)
class BBox:
    """Page coordinates, origin top-left, as PyMuPDF reports them."""

    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def height(self) -> float:
        return max(0.0, self.y1 - self.y0)

    @property
    def area(self) -> float:
        return self.width * self.height

    @property
    def x_midpoint(self) -> float:
        """Used by the §10 column clustering, which clusters block x-midpoints."""
        return (self.x0 + self.x1) / 2


@dataclass(frozen=True, slots=True)
class Span:
    text: str
    size: float
    flags: int
    bbox: BBox | None = None
    """Span extent. Needed by table detection, which recognises a table by finding word
    starts that align vertically across consecutive lines; line-level extents cannot show
    that. Optional so a reader that cannot report it stays conformant — table detection
    then simply never fires, which the OUTPUT_CONTRACT.md §3 fallback already covers."""

    @property
    def bold(self) -> bool:
        return bool(self.flags & BOLD_FLAG)

    @property
    def superscript(self) -> bool:
        return bool(self.flags & SUPERSCRIPT_FLAG)


@dataclass(frozen=True, slots=True)
class Line:
    spans: tuple[Span, ...]
    bbox: BBox

    @property
    def text(self) -> str:
        return "".join(span.text for span in self.spans)

    @property
    def max_size(self) -> float:
        return max((span.size for span in self.spans), default=0.0)


@dataclass(frozen=True, slots=True)
class Block:
    type: BlockType
    bbox: BBox
    lines: tuple[Line, ...] = field(default=())

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)

    @property
    def is_text(self) -> bool:
        return self.type is BlockType.TEXT


@dataclass(frozen=True, slots=True)
class PageSize:
    width: float
    height: float

    @property
    def area(self) -> float:
        return self.width * self.height


@runtime_checkable
class PdfReader(Protocol):
    """Every PDF capability the pipeline is permitted to depend on."""

    #: Identifies the backing library and version. Flows into the sidecar's
    #: ``tool_versions`` and into the :class:`~pdfepub2md.store.StageKey` tool version,
    #: so an implementation swap correctly invalidates cached page work.
    tool_version: str

    def open(self, path: Path, password: str | None = None) -> DocumentHandle:
        """Raises :class:`Encrypted` or :class:`ParseError`."""
        ...

    def close(self, doc: DocumentHandle) -> None: ...

    def page_count(self, doc: DocumentHandle) -> int: ...

    def page_size(self, doc: DocumentHandle, page_no: int) -> PageSize: ...

    def metadata(self, doc: DocumentHandle) -> dict[str, Any]: ...

    def page_text(self, doc: DocumentHandle, page_no: int) -> str:
        """Plain text, PyMuPDF ``get_text("text")`` semantics."""
        ...

    def page_image_coverage(self, doc: DocumentHandle, page_no: int) -> float:
        """Summed image-block area over page area, clamped to 1 (PIPELINE.md §2)."""
        ...

    def page_blocks(self, doc: DocumentHandle, page_no: int) -> tuple[Block, ...]:
        """Blocks in reading order, the ``sort=True`` baseline of OUTPUT_CONTRACT.md §10."""
        ...

    def render_png(self, doc: DocumentHandle, page_no: int, dpi: int) -> bytes: ...
