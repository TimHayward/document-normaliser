"""Rule identifiers and the literal syntax OUTPUT_CONTRACT.md fixes.

The patterns here are the single definition of the contract's surface syntax. Emitters
build anchors and flags from these helpers, and the validator checks against these same
patterns, so an emitter and the validator cannot drift apart.
"""

from __future__ import annotations

import re

# --- §7 anchors -------------------------------------------------------------------

PAGE_ANCHOR_RE = re.compile(r"^<!-- p\.(\d+) -->$")
ITEM_ANCHOR_RE = re.compile(r"^<!-- item: (\S+) -->$")

# --- §9 extraction status flags ---------------------------------------------------

STATUS_FLAG_RE = re.compile(
    r"^<!-- extraction: (ocr|vision); status: (low_confidence|suspect) -->$"
)
PAGE_FAILURE_RE = re.compile(r"^<!-- p\.(\d+): extraction failed \(([a-z_]+)\) -->$")

#: Every HTML comment form the contract permits. Any other comment is raw HTML.
PERMITTED_COMMENTS = (PAGE_ANCHOR_RE, ITEM_ANCHOR_RE, STATUS_FLAG_RE, PAGE_FAILURE_RE)

#: §9. Regions the vision model could not read.
ILLEGIBLE = "⟦illegible⟧"


def page_anchor(page: int) -> str:
    """§7. ``<!-- p.14 -->``"""
    return f"<!-- p.{page} -->"


def item_anchor(href: str) -> str:
    """§7. ``<!-- item: ch03.xhtml -->``"""
    return f"<!-- item: {href} -->"


def status_flag(route: str, status: str) -> str:
    """§9. Precedes any page whose status is ``low_confidence`` or ``suspect``."""
    return f"<!-- extraction: {route}; status: {status} -->"


def failure_marker(page: int, reason: str) -> str:
    """§9. A failed page emits exactly this line and nothing else for that page."""
    return f"<!-- p.{page}: extraction failed ({reason}) -->"


# --- rule identifiers -------------------------------------------------------------


class Rule:
    """Stable ids, referenced by the malformed-sample corpus in tests."""

    ENCODING_LF = "encoding.lf"
    ENCODING_TRAILING_WHITESPACE = "encoding.trailing_whitespace"
    ENCODING_BLANK_LINES = "encoding.blank_lines"
    HEADING_H1_REQUIRED = "heading.h1_required"
    HEADING_H1_UNIQUE = "heading.h1_unique"
    HEADING_GAP_FREE = "heading.gap_free"
    ANCHOR_FORMAT = "anchor.format"
    HTML_RAW = "html.raw"
    TABLE_PIPE_SYNTAX = "table.pipe_syntax"
    FOOTNOTE_UNDEFINED = "footnote.undefined"
    FOOTNOTE_UNREFERENCED = "footnote.unreferenced"
    WHITESPACE_HARD_WRAP = "whitespace.hard_wrap"
    FRAGMENT_ANCHOR = "fragment.anchor"
