"""Deterministic EPUB fixture generators (WP11, TEST_STRATEGY.md §1).

Built with stdlib ``zipfile`` and hand-written XHTML, so the ground truth is exact by
construction and nothing about the fixture depends on the library under test — the same
reasoning that makes the PDF fixtures use ReportLab rather than PyMuPDF.

The OPF deliberately sits under ``OEBPS/`` rather than at the zip root. Href resolution
relative to the OPF directory is the classic EPUB bug, and a fixture with the OPF at the
root would never catch it.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass, field
from io import BytesIO

CONTAINER_XML = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""


@dataclass(frozen=True, slots=True)
class EpubFixture:
    identifier: str
    data: bytes
    spine: tuple[str, ...] = field(default=())
    """Item hrefs in reading order, zip-root-relative."""
    title: str | None = None


def _document(body: str, title: str = "Chapter") -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops">\n'
        f"<head><title>{title}</title></head>\n<body>\n{body}\n</body></html>"
    )


def _opf(title: str, items: list[tuple[str, str, str]], spine: list[str]) -> str:
    manifest = "\n".join(
        f'    <item id="{item_id}" href="{href}" media-type="{media}"/>'
        for item_id, href, media in items
    )
    itemrefs = "\n".join(f'    <itemref idref="{idref}"/>' for idref in spine)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f"    <dc:title>{title}</dc:title>\n"
        '    <dc:identifier id="id">urn:uuid:fixture</dc:identifier>\n'
        "  </metadata>\n"
        f"  <manifest>\n{manifest}\n  </manifest>\n"
        f"  <spine>\n{itemrefs}\n  </spine>\n"
        "</package>"
    )


#: A fixed mtime for every zip member. `writestr` with a bare name stamps the *current*
#: time into the entry, so the same fixture would hash differently on every run — and the
#: emitted front matter carries `sha256` of the source file, which the golden diff of
#: TEST_STRATEGY.md §3 compares. Any constant would do; this is the zip epoch.
_ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)


def _build(members: dict[str, str | bytes]) -> bytes:
    """Write an OCF zip. ``mimetype`` goes first and uncompressed, per the OCF spec."""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            zipfile.ZipInfo("mimetype", _ZIP_EPOCH),
            "application/epub+zip",
            zipfile.ZIP_STORED,
        )
        for name, content in members.items():
            archive.writestr(zipfile.ZipInfo(name, _ZIP_EPOCH), content, zipfile.ZIP_DEFLATED)
    return buffer.getvalue()


# --- F11 ------------------------------------------------------------------------------

F11_TITLE = "A Standard EPUB"
F11_ALT = "A diagram of the apparatus"
F11_PARAGRAPHS = (
    "The apparatus records a definite outcome even though the formalism assigns "
    "amplitudes to every branch of the evolving state.",
    "A measurement is an interaction like any other, distinguished only by the scale of "
    "the systems involved in it.",
    "The record is stable and the branch that carries it no longer interferes with the "
    "branches that do not.",
)
F11_SPINE = ("OEBPS/ch01.xhtml", "OEBPS/ch02.xhtml", "OEBPS/ch03.xhtml")


def f11_standard_epub3() -> EpubFixture:
    """F11: known spine of 3 items, images with alt text.

    Assertion: item order equals spine order; anchors present per item; figure markers
    carry alt text.
    """
    chapters = {
        "OEBPS/ch01.xhtml": _document(
            f"<h1>Chapter One</h1>\n<p>{F11_PARAGRAPHS[0]}</p>\n"
            f'<img src="fig.png" alt="{F11_ALT}"/>',
            "Chapter One",
        ),
        # The h2 -> h4 jump is deliberate. OUTPUT_CONTRACT.md §2 says "Depth is never
        # skipped: a jump from H2 to H4 in the source is emitted as H2 then H3", and this
        # is the only fixture that gives that rule a true positive: PDF heading levels are
        # ranked from distinct font sizes and come out contiguous by construction, so no
        # PDF fixture can carry a gap however it is written. XHTML can, and real books do.
        "OEBPS/ch02.xhtml": _document(
            f"<h1>Chapter Two</h1>\n<h2>Preliminaries</h2>\n<p>{F11_PARAGRAPHS[1]}</p>\n"
            "<h4>A subsection that skips a level</h4>\n"
            "<ul><li>First consideration</li><li>Second consideration</li></ul>",
            "Chapter Two",
        ),
        "OEBPS/ch03.xhtml": _document(
            f"<h1>Chapter Three</h1>\n<p>{F11_PARAGRAPHS[2]}</p>\n"
            "<table><tr><th>Region</th><th>Q1</th></tr>"
            "<tr><td>North</td><td>4,120</td></tr>"
            "<tr><td>South</td><td>3,077</td></tr></table>",
            "Chapter Three",
        ),
    }
    opf = _opf(
        F11_TITLE,
        [
            ("ch01", "ch01.xhtml", "application/xhtml+xml"),
            ("ch02", "ch02.xhtml", "application/xhtml+xml"),
            ("ch03", "ch03.xhtml", "application/xhtml+xml"),
            ("fig", "fig.png", "image/png"),
        ],
        ["ch01", "ch02", "ch03"],
    )
    return EpubFixture(
        identifier="F11",
        data=_build(
            {
                "META-INF/container.xml": CONTAINER_XML,
                "OEBPS/content.opf": opf,
                "OEBPS/fig.png": b"\x89PNG\r\n\x1a\n",
                **chapters,
            }
        ),
        spine=F11_SPINE,
        title=F11_TITLE,
    )


# --- F12 ------------------------------------------------------------------------------

F12_NOTE_TEXT = "See Hartley, Ledgers, page 40."
F12_CROSS_NOTE_TEXT = "Zurek gives the standard account of einselection."
F12_LEGACY_NOTE_TEXT = "An EPUB2 note, carried only by its class attribute."


def f12_epub_type_footnotes() -> EpubFixture:
    """F12: ``epub:type`` footnotes, including one resolved across items.

    Assertion: notes emitted as GFM footnotes; note bodies absent from their original
    position. The cross-item note also exercises §7's "in-item or cross-item via manifest
    href", which an in-item-only implementation would silently fail.

    A third note uses the EPUB2 legacy shape — no ``epub:type``, only a class — to cover
    the heuristic §7 marks [unverified].
    """
    chapter = _document(
        "<h1>Notes and References</h1>\n"
        '<p>A claim needing support<a epub:type="noteref" href="#n1" id="r1">1</a>.</p>\n'
        "<p>A second claim resolved across items"
        '<a epub:type="noteref" href="notes.xhtml#n2" id="r2">2</a>.</p>\n'
        '<p>A legacy reference<a href="#ln1" id="r3">3</a>.</p>\n'
        f'<aside epub:type="footnote" id="n1"><p>{F12_NOTE_TEXT}</p></aside>\n'
        f'<div class="footnote" id="ln1"><p>{F12_LEGACY_NOTE_TEXT}</p></div>',
        "Notes and References",
    )
    notes = _document(
        f'<aside epub:type="endnote" id="n2"><p>{F12_CROSS_NOTE_TEXT}</p></aside>',
        "Notes",
    )
    opf = _opf(
        "Footnote Handling",
        [
            ("ch01", "ch01.xhtml", "application/xhtml+xml"),
            ("notes", "notes.xhtml", "application/xhtml+xml"),
        ],
        ["ch01", "notes"],
    )
    return EpubFixture(
        identifier="F12",
        data=_build(
            {
                "META-INF/container.xml": CONTAINER_XML,
                "OEBPS/content.opf": opf,
                "OEBPS/ch01.xhtml": chapter,
                "OEBPS/notes.xhtml": notes,
            }
        ),
        spine=("OEBPS/ch01.xhtml", "OEBPS/notes.xhtml"),
        title="Footnote Handling",
    )


# --- F13 ------------------------------------------------------------------------------

ENCRYPTION_XML = """<?xml version="1.0" encoding="UTF-8"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <EncryptedData xmlns="http://www.w3.org/2001/04/xmlenc#">
    <CipherData><CipherReference URI="OEBPS/ch01.xhtml"/></CipherData>
  </EncryptedData>
</encryption>
"""


def f13_drm_epub() -> EpubFixture:
    """F13: a container carrying ``META-INF/encryption.xml``.

    Assertion: REJECTED with reason ``drm_protected``, no extraction attempted, bundle
    continues. The chapter is deliberately readable, so a test asserting refusal is
    asserting the *check ran first* rather than that reading happened to fail.
    """
    opf = _opf(
        "Protected Book",
        [("ch01", "ch01.xhtml", "application/xhtml+xml")],
        ["ch01"],
    )
    return EpubFixture(
        identifier="F13",
        data=_build(
            {
                "META-INF/container.xml": CONTAINER_XML,
                "META-INF/encryption.xml": ENCRYPTION_XML,
                "OEBPS/content.opf": opf,
                "OEBPS/ch01.xhtml": _document("<h1>Readable</h1><p>Plain text.</p>"),
            }
        ),
        spine=("OEBPS/ch01.xhtml",),
        title="Protected Book",
    )


def f13_font_obfuscation_only() -> EpubFixture:
    """A DRM-free book whose ``encryption.xml`` covers only an obfuscated font.

    RISKS.md R9's known false rejection, made concrete. The current rule refuses this file
    because distinguishing entry types risks silently dropping encrypted *content*; the
    fixture exists so the behaviour is pinned and the cost is visible if the rule is ever
    revisited with data.
    """
    encryption = ENCRYPTION_XML.replace("OEBPS/ch01.xhtml", "OEBPS/font.otf")
    opf = _opf("Obfuscated Fonts", [("ch01", "ch01.xhtml", "application/xhtml+xml")], ["ch01"])
    return EpubFixture(
        identifier="F13-fonts",
        data=_build(
            {
                "META-INF/container.xml": CONTAINER_XML,
                "META-INF/encryption.xml": encryption,
                "OEBPS/content.opf": opf,
                "OEBPS/ch01.xhtml": _document("<h1>Readable</h1><p>Plain text.</p>"),
            }
        ),
        spine=("OEBPS/ch01.xhtml",),
        title="Obfuscated Fonts",
    )


def malformed_spine_item() -> EpubFixture:
    """A book whose middle chapter is missing from the archive.

    §7: "a single malformed spine item is skipped with a page-style failure marker and the
    file continues". A book with one broken chapter is still worth reading.
    """
    opf = _opf(
        "One Broken Chapter",
        [
            ("ch01", "ch01.xhtml", "application/xhtml+xml"),
            ("ch02", "missing.xhtml", "application/xhtml+xml"),
            ("ch03", "ch03.xhtml", "application/xhtml+xml"),
        ],
        ["ch01", "ch02", "ch03"],
    )
    return EpubFixture(
        identifier="F-broken-item",
        data=_build(
            {
                "META-INF/container.xml": CONTAINER_XML,
                "OEBPS/content.opf": opf,
                "OEBPS/ch01.xhtml": _document("<h1>First</h1><p>The first chapter.</p>"),
                "OEBPS/ch03.xhtml": _document("<h1>Third</h1><p>The third chapter.</p>"),
            }
        ),
        spine=("OEBPS/ch01.xhtml", "OEBPS/missing.xhtml", "OEBPS/ch03.xhtml"),
        title="One Broken Chapter",
    )


GENERATORS = {
    "F11": f11_standard_epub3,
    "F12": f12_epub_type_footnotes,
    "F13": f13_drm_epub,
}
