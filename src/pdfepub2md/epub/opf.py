"""OPF manifest and spine parsing (PIPELINE.md §7 step 2).

§7: "Spine order is the document order; manifest items not in the spine are consulted only
when referenced (images, notes)." That asymmetry is the whole point of this module — the
manifest says what exists, the spine says what the book *is*, and conflating them would
emit cover images and note files as though they were chapters.

Hrefs in the OPF are relative to the OPF's own directory, not to the zip root, so every
path returned here is resolved against that base. Getting this wrong is the classic EPUB
bug: it works on books whose OPF sits at the root and fails on every book that uses an
``OEBPS/`` directory.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass
from typing import Any

from pdfepub2md.epub.container import EpubContainer, EpubParseError, parse


@dataclass(frozen=True, slots=True)
class ManifestItem:
    item_id: str
    href: str
    """Zip-root-relative, already resolved against the OPF directory."""
    media_type: str

    @property
    def is_document(self) -> bool:
        return self.media_type in ("application/xhtml+xml", "text/html")


@dataclass(frozen=True, slots=True)
class Package:
    """The parsed OPF: everything that exists, and the order the book is read in."""

    manifest: dict[str, ManifestItem]
    spine: tuple[str, ...]
    """Manifest ids in reading order."""
    title: str | None
    base: str
    """Directory the OPF lives in; hrefs inside documents resolve against it."""

    def spine_items(self) -> list[ManifestItem]:
        """Spine entries that exist in the manifest, in order.

        A spine ``idref`` naming nothing is skipped rather than fatal: it is one missing
        chapter in an otherwise readable book, and §7 only makes a malformed *container or
        OPF* fatal.
        """
        return [self.manifest[idref] for idref in self.spine if idref in self.manifest]

    def by_href(self, href: str) -> ManifestItem | None:
        for item in self.manifest.values():
            if item.href == href:
                return item
        return None


def parse_package(container: EpubContainer, opf_path: str) -> Package:
    """Read the OPF into a :class:`Package`."""
    soup = parse(container.read_text(opf_path))
    base = posixpath.dirname(opf_path)

    manifest: dict[str, ManifestItem] = {}
    for element in soup.find_all("item"):
        item_id = element.get("id")
        href = element.get("href")
        if not item_id or not href:
            continue
        manifest[str(item_id)] = ManifestItem(
            item_id=str(item_id),
            href=resolve(base, str(href)),
            media_type=str(element.get("media-type") or ""),
        )

    spine_element = soup.find("spine")
    spine = tuple(
        str(itemref.get("idref"))
        for itemref in (spine_element.find_all("itemref") if spine_element else [])
        if itemref.get("idref")
    )
    if not spine:
        raise EpubParseError("OPF declares no spine; nothing defines reading order")

    return Package(manifest=manifest, spine=spine, title=_title(soup), base=base)


def _title(soup: Any) -> str | None:
    """``dc:title``, which OUTPUT_CONTRACT.md §2 prefers for the document H1."""
    element = soup.find("dc:title") or soup.find("title")
    if element is None:
        return None
    text = element.get_text().strip()
    return text or None


def resolve(base: str, href: str) -> str:
    """Resolve *href* against *base*, returning a zip-root-relative path.

    Fragments are dropped: a link to ``ch03.xhtml#note7`` names the same *file* as a link
    to ``ch03.xhtml``, and callers that care about the fragment read it separately.
    """
    href = href.split("#", 1)[0]
    if not href:
        return ""
    joined = posixpath.join(base, href) if base else href
    return posixpath.normpath(joined).lstrip("./")
