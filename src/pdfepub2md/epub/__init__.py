"""WP09 — the EPUB path (PIPELINE.md §7, decision D6)."""

from pdfepub2md.epub.container import (
    ArchiveBomb,
    DrmProtected,
    EpubContainer,
    EpubError,
    EpubParseError,
)
from pdfepub2md.epub.convert import EpubDocument, convert_epub
from pdfepub2md.epub.html import HtmlConverter
from pdfepub2md.epub.notes import NOTES_UNRESOLVED, NoteIndex, build_index
from pdfepub2md.epub.opf import ManifestItem, Package, parse_package

__all__ = [
    "NOTES_UNRESOLVED",
    "ArchiveBomb",
    "DrmProtected",
    "EpubContainer",
    "EpubDocument",
    "EpubError",
    "EpubParseError",
    "HtmlConverter",
    "ManifestItem",
    "NoteIndex",
    "Package",
    "build_index",
    "convert_epub",
    "parse_package",
]
