"""Footnote and endnote resolution for EPUB (PIPELINE.md §7 step 4).

§7: ``epub:type="noteref"`` links resolve to their target ``aside
epub:type="footnote|endnote"``, in-item or cross-item via the manifest href; the note is
emitted as a GFM footnote at the reference's section per OUTPUT_CONTRACT.md §4, and the
resolved body is suppressed at its original location.

EPUB has a real advantage over the PDF path here: the markup *states* which link is a note
reference, so nothing has to be inferred from superscript typography and there is no
exponent-versus-reference ambiguity to resolve document-wide.

That advantage disappears for EPUB2, which predates ``epub:type``. §7 permits a heuristic —
anchors whose target carries a class containing ``footnote`` or ``note`` — and marks its
coverage [unverified], with the fallback that unresolved notes stay plain links and the
sidecar records ``notes_unresolved``. Both branches are implemented; the warning is what
makes the heuristic's failures visible rather than silent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup, Tag

from pdfepub2md.epub.container import PARSER, EpubContainer, EpubError
from pdfepub2md.epub.opf import Package, resolve

EPUB_TYPE = "epub:type"
NOTEREF = "noteref"
NOTE_TYPES = ("footnote", "endnote", "rearnote")

#: §7's legacy heuristic. Matched against the *target* element's class, not the link's.
_LEGACY_CLASS_RE = re.compile(r"(?:^|[\s_-])(?:foot)?note", re.IGNORECASE)

#: Warning recorded when a reference could not be resolved (METADATA_SCHEMA.md §1).
NOTES_UNRESOLVED = "notes_unresolved"


@dataclass(frozen=True, slots=True)
class Note:
    """A resolved note: where it was referenced, and what it says."""

    identifier: str
    """The GFM footnote label. Sequential rather than taken from the source, because
    source ids are arbitrary strings and §4's syntax needs something short and unique."""

    text: str
    source_href: str
    source_id: str


@dataclass
class NoteIndex:
    """Notes resolved across the whole book, keyed by the link that referenced them.

    Built before any item is serialised, because a reference in chapter 3 may point at a
    note living in ``notes.xhtml`` — resolving during serialisation would mean either
    reading ahead or emitting a dangling reference.
    """

    by_reference: dict[tuple[str, str], Note] = field(default_factory=dict)
    """(referencing item href, link href with fragment) → note."""

    suppressed: dict[str, set[str]] = field(default_factory=dict)
    """item href → element ids whose content is emitted as a definition instead."""

    unresolved: bool = False
    """Whether any noteref could not be resolved. Surfaces as ``notes_unresolved``."""

    def for_item(self, href: str) -> set[str]:
        return self.suppressed.get(href, set())

    def lookup(self, item_href: str, link_href: str) -> Note | None:
        return self.by_reference.get((item_href, link_href))

    def notes_in(self, item_href: str) -> list[Note]:
        """Notes referenced from *item_href*, in the order they were found."""
        return [
            note
            for (referencing, _), note in self.by_reference.items()
            if referencing == item_href
        ]


def build_index(container: EpubContainer, package: Package) -> NoteIndex:
    """Resolve every note reference in the book."""
    index = NoteIndex()
    documents: dict[str, BeautifulSoup] = {}

    def document(href: str) -> BeautifulSoup | None:
        if href not in documents:
            try:
                documents[href] = BeautifulSoup(container.read_text(href), PARSER)
            except EpubError:
                return None
        return documents[href]

    counter = 0
    for item in package.spine_items():
        soup = document(item.href)
        if soup is None:
            continue

        for link in soup.find_all("a", href=True):
            if not _is_noteref(link):
                continue

            raw_href = str(link["href"])
            target_href = resolve(_directory(item.href), raw_href) or item.href
            fragment = raw_href.split("#", 1)[1] if "#" in raw_href else ""
            if not fragment:
                index.unresolved = True
                continue

            target_soup = document(target_href)
            element = target_soup.find(id=fragment) if target_soup else None
            if element is None or not _is_note_body(element):
                index.unresolved = True
                continue

            counter += 1
            text = _note_text(element)
            if not text:
                index.unresolved = True
                continue

            index.by_reference[(item.href, raw_href)] = Note(
                identifier=str(counter),
                text=text,
                source_href=target_href,
                source_id=fragment,
            )
            index.suppressed.setdefault(target_href, set()).add(fragment)

    return index


def _directory(href: str) -> str:
    return href.rsplit("/", 1)[0] if "/" in href else ""


def _is_noteref(link: Tag) -> bool:
    """Whether *link* is a note reference, by markup or by the legacy heuristic."""
    declared = str(link.get(EPUB_TYPE) or "")
    if NOTEREF in declared.split():
        return True
    # EPUB2 has no epub:type. Any same-document anchor is a candidate; whether it is
    # really a note is decided by looking at what it points *at* (_is_note_body).
    return str(link.get("href", "")).startswith("#") or "#" in str(link.get("href", ""))


def _is_note_body(element: Tag) -> bool:
    """Whether the link's target is a note body.

    Declared ``epub:type`` is conclusive. Otherwise §7's heuristic applies: the element
    carries a class containing "note" or "footnote". Requiring evidence on the *target*
    keeps ordinary cross-references — a link to another chapter, an index entry — from
    being swallowed, which matters because ``_is_noteref`` deliberately admits every
    fragment link as a candidate.
    """
    declared = str(element.get(EPUB_TYPE) or "")
    if any(note_type in declared.split() for note_type in NOTE_TYPES):
        return True

    classes = element.get("class") or []
    if isinstance(classes, str):
        classes = classes.split()
    return any(_LEGACY_CLASS_RE.search(str(value)) for value in classes)


def _note_text(element: Tag) -> str:
    """The note's text, as a single line.

    A note body usually wraps its text in a ``p``, and often repeats the marker as a
    back-link; both are flattened away because §4 wants the note text, not its
    presentation.
    """
    clone = BeautifulSoup(str(element), PARSER)
    for back_link in clone.find_all("a"):
        if str(back_link.get(EPUB_TYPE) or "") == "backlink" or not back_link.get_text().strip():
            back_link.decompose()
    text = " ".join(clone.get_text(" ").split())
    return text
