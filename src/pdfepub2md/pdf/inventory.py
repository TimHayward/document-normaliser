"""PdfInventory — PIPELINE.md §2, and the PageRoute pass over its output.

Inventory is a whole-document stage because it owns the page count and the metadata
title, and because reading each page's text once and reusing it for both signals and
routing keeps a 2000-page file (ARCHITECTURE.md §6) to a single pass.

It is no longer document-scoped for the *lexicon*: since R8, ``lexicon_hit_rate`` is
measured against a fixed vocabulary rather than the document's own repeated tokens, so
every page can be scored independently. That independence is what lets TEST_STRATEGY.md
§4 replay routing offline from recorded signals without re-reading the file.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pdfepub2md.pdf.reader import DocumentHandle, PdfReader
from pdfepub2md.pdf.route import DEFAULT_THRESHOLDS, RoutingThresholds, route_page
from pdfepub2md.pdf.signals import Lexicon, default_lexicon, signals_for
from pdfepub2md.schemas import PageSignals, RouteDecision

STAGE_NAME = "pdf_inventory"


@dataclass(frozen=True, slots=True)
class PdfInventory:
    """The §2 output: page count plus per-page signals, and the routes chosen from them."""

    page_count: int
    signals: tuple[PageSignals, ...]
    routes: tuple[RouteDecision, ...]
    title: str | None
    """Document metadata title, if the PDF declares one. OUTPUT_CONTRACT.md §2 prefers
    it for the document H1 over any detected title-sized text."""

    warnings: tuple[str, ...] = ()
    """Non-fatal conditions, in the form METADATA_SCHEMA.md §1 ``warnings`` expects."""

    def route_for(self, page: int) -> RouteDecision:
        return self.routes[page - 1]


def take_inventory(
    reader: PdfReader,
    doc: DocumentHandle,
    thresholds: RoutingThresholds = DEFAULT_THRESHOLDS,
    lexicon: Lexicon | None = None,
) -> PdfInventory:
    """Read every page once, then compute signals and routes.

    *lexicon* defaults to the vendored English wordlist, so rule 3 works without the
    caller supplying anything. Passing :data:`~pdfepub2md.pdf.signals.EMPTY_LEXICON`
    scores every page 0.0 and would send the whole document to OCR, so callers that want
    rule 3 off must disable the rule rather than empty the vocabulary — see
    :class:`~pdfepub2md.pdf.route.RoutingThresholds`.
    """
    lexicon = default_lexicon() if lexicon is None else lexicon
    page_count = reader.page_count(doc)
    pages = range(1, page_count + 1)

    texts = [reader.page_text(doc, page) for page in pages]
    signals = tuple(
        signals_for(texts[page - 1], reader.page_image_coverage(doc, page), lexicon)
        for page in pages
    )
    routes = tuple(
        route_page(page, signals[page - 1], thresholds) for page in pages
    )
    return PdfInventory(
        page_count=page_count,
        signals=signals,
        routes=routes,
        title=_metadata_title(reader, doc),
        warnings=_warnings(signals, thresholds),
    )


def _warnings(signals: tuple[PageSignals, ...], thresholds: RoutingThresholds) -> tuple[str, ...]:
    """Flag a document the lexicon does not cover.

    When every page carrying real text scores below the threshold, the cause is either a
    mis-mapped text layer or a language the wordlist does not cover, and rule 3 cannot
    tell those apart (RISKS.md R11). Either way the whole document is about to route to
    OCR and may escalate to the paid vision path, so the condition is recorded rather than
    left to be inferred from a surprising bill. D3 forbids silent degradation.
    """
    minimum = thresholds.min_lexicon_hit_rate
    if minimum is None:
        return ()

    substantive = [page for page in signals if page.chars >= thresholds.min_chars]
    if not substantive:
        return ()
    if all(page.lexicon_hit_rate < minimum for page in substantive):
        return ("lexicon_coverage_low",)
    return ()


def inventory_for_path(
    reader: PdfReader,
    path: Path,
    password: str | None = None,
    thresholds: RoutingThresholds = DEFAULT_THRESHOLDS,
    lexicon: Lexicon | None = None,
) -> PdfInventory:
    """Open, inventory, close. Raises :class:`~pdfepub2md.pdf.reader.Encrypted` or
    :class:`~pdfepub2md.pdf.reader.ParseError` for the caller to map to reason codes."""
    doc = reader.open(path, password)
    try:
        return take_inventory(reader, doc, thresholds, lexicon)
    finally:
        reader.close(doc)


def _metadata_title(reader: PdfReader, doc: DocumentHandle) -> str | None:
    """The declared title, or None.

    Producers routinely leave a generator's default in this field ("untitled",
    "Microsoft Word - draft.doc"), so an empty or whitespace-only value is treated as
    absent and §2's next fallback takes over.
    """
    title = str(reader.metadata(doc).get("title") or "").strip()
    return title or None
