"""WP05 — the PdfReader seam, page inventory and routing."""

from pdfepub2md.pdf.inventory import PdfInventory, inventory_for_path, take_inventory
from pdfepub2md.pdf.reader import (
    BBox,
    Block,
    BlockType,
    DocumentHandle,
    Encrypted,
    Line,
    PageSize,
    ParseError,
    PdfError,
    PdfReader,
    Span,
)
from pdfepub2md.pdf.route import DEFAULT_THRESHOLDS, RoutingThresholds, route_page
from pdfepub2md.pdf.signals import (
    EMPTY_LEXICON,
    Lexicon,
    default_lexicon,
    lexicon_hit_rate,
    replacement_ratio,
    signals_for,
)

__all__ = [
    "DEFAULT_THRESHOLDS",
    "EMPTY_LEXICON",
    "BBox",
    "Block",
    "BlockType",
    "DocumentHandle",
    "Encrypted",
    "Lexicon",
    "Line",
    "PageSize",
    "ParseError",
    "PdfError",
    "PdfInventory",
    "PdfReader",
    "RoutingThresholds",
    "Span",
    "default_lexicon",
    "inventory_for_path",
    "lexicon_hit_rate",
    "replacement_ratio",
    "route_page",
    "signals_for",
    "take_inventory",
]
