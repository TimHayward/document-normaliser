"""WP10 — assembly, post-processing and emission."""

from pdfepub2md.assemble.assemble import DocumentIdentity, assemble
from pdfepub2md.assemble.emit import emit, render, sanitise_stem
from pdfepub2md.assemble.footnotes import resolve as resolve_footnotes
from pdfepub2md.assemble.postprocess import (
    Furniture,
    build_vocabulary,
    dehyphenate,
    find_furniture,
    normalise,
    strip_furniture,
)

__all__ = [
    "DocumentIdentity",
    "Furniture",
    "assemble",
    "build_vocabulary",
    "dehyphenate",
    "emit",
    "find_furniture",
    "normalise",
    "render",
    "resolve_footnotes",
    "sanitise_stem",
    "strip_furniture",
]
