"""WP01b — mechanical conformance to OUTPUT_CONTRACT.md."""

from pdfepub2md.contract.rules import (
    ILLEGIBLE,
    Rule,
    failure_marker,
    item_anchor,
    page_anchor,
    status_flag,
)
from pdfepub2md.contract.validator import Violation, check_body, check_document, check_fragment

__all__ = [
    "ILLEGIBLE",
    "Rule",
    "Violation",
    "check_body",
    "check_document",
    "check_fragment",
    "failure_marker",
    "item_anchor",
    "page_anchor",
    "status_flag",
]
