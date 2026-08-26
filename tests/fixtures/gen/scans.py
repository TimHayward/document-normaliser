"""Scanned-page fixtures and the degradation script (WP11, TEST_STRATEGY.md §1 and §4).

F06 is F01 "rasterised then re-embedded as an image-only PDF" — a clean 300 dpi scan whose
ground truth is exact, because it was generated from a document we wrote.

F07 is F06 "with synthetic noise, blur and skew applied by committed script". §4 requires
that script to be parameterised, because the calibration sweep builds its set from "F06, F07
variants swept across noise, blur, skew and dpi parameters ... each with exact ground truth".
:class:`Degradation` is those parameters, and :data:`F07_DEGRADATION` is the operating point
the fixture ships at.

Everything is seeded. A fixture that degraded differently on each run would make the
baseline of §3 meaningless — the metric envelope compares runs, so the input has to be
identical across them.

The generators are cached for the same reason they can be: they are pure functions of their
parameters. Rasterising two 300 dpi pages and degrading them is about a second, and the
suite asks for the same fixture a dozen times.
"""

from __future__ import annotations

import io
import random
import re
from dataclasses import dataclass
from functools import cache

import pymupdf  # noqa: TID251 - rasterising and re-embedding needs the writer API
from PIL import Image, ImageFilter

from tests.fixtures.gen.pdfs import PdfFixture, f01_born_digital, mis_map

#: PIPELINE.md §5 renders at 300 dpi, so a fixture standing in for a scan is made at 300.
SCAN_DPI = 300

#: The RNG seed. Fixed so the noise is identical on every run.
NOISE_SEED = 7


@dataclass(frozen=True, slots=True)
class Degradation:
    """One point in the §4 sweep space."""

    blur: float = 0.0
    """Gaussian blur radius, in pixels of the rendered page."""

    noise: float = 0.0
    """Fraction of pixels replaced with random values."""

    skew: float = 0.0
    """Rotation in degrees. Real scans are rarely square on the platen."""

    scale: float = 1.0
    """Resampling factor. Standing in for a lower capture resolution: shrinking and leaving
    it shrunk is what destroys glyph detail, which is the dominant cause of OCR failure on
    real scans — more so than noise."""

    def apply(self, image: Image.Image) -> Image.Image:
        out = image
        if self.scale != 1.0:
            size = (int(out.width * self.scale), int(out.height * self.scale))
            out = out.resize(size, Image.BILINEAR)
        if self.skew:
            out = out.rotate(self.skew, resample=Image.BILINEAR, fillcolor=255, expand=True)
        if self.blur:
            out = out.filter(ImageFilter.GaussianBlur(self.blur))
        if self.noise:
            out = _add_noise(out, self.noise)
        return out


#: F07's operating point, chosen by sweeping against the real engine rather than guessed.
#: Measured at page confidence ~19 with ~20 words still read: past the escalation threshold
#: of 70, below the 40 the fabrication signature of §6 requires, and — critically — with a
#: non-empty OCR result, since the agreement score needs something to compare against.
#: Noise carries most of the degradation here. Scaling alone produces a cliff rather than a
#: slope (see R12): glyphs survive until they suddenly do not.
F07_DEGRADATION = Degradation(blur=0.4, noise=0.30, skew=0.8, scale=0.75)

#: A gentler point that must still be accepted, pinning the other side of the band.
MILD_DEGRADATION = Degradation(blur=0.3, noise=0.01, skew=0.3, scale=0.90)

#: The operating point that exposes R12: most of the page is lost, yet confidence stays
#: high because Tesseract is confident about the little it still recognises.
RECALL_COLLAPSE = Degradation(blur=0.8, noise=0.04, skew=0.8, scale=0.70)


def _add_noise(image: Image.Image, fraction: float) -> Image.Image:
    """Replace *fraction* of pixels with random grey values.

    Built as a mask-and-composite over whole-image buffers rather than a per-pixel loop: a
    300 dpi A4 page is about 8.7 million pixels, and looping in Python turns fixture
    generation from milliseconds into tens of seconds.
    """
    rng = random.Random(NOISE_SEED)
    count = image.width * image.height

    # ``randbytes`` fills the whole buffer in one C call; a generator expression calling
    # ``randrange`` per pixel takes tens of seconds on a 300 dpi page, which the §4 sweep
    # pays for once per variant. Both remain fully seeded, so the fixture stays identical
    # across runs — which the §3 baseline depends on.
    noise = Image.frombytes("L", image.size, rng.randbytes(count))
    threshold = int(fraction * 256)
    mask = Image.frombytes("L", image.size, rng.randbytes(count)).point(
        lambda value: 255 if value < threshold else 0
    )
    return Image.composite(noise, image, mask)


#: A fixed timestamp for every generated PDF, in place of PyMuPDF's "now".
FIXED_DATE = "D:20240101000000Z"

#: A fixed trailer /ID, in place of the random one PyMuPDF writes. Measured: this was the
#: *only* thing that differed between two saves of an identical fixture — 59 bytes in the
#: trailer of a 17 MB file, and enough to change its SHA-256 on every run.
FIXED_ID = b"/ID[<%s><%s>]" % (b"0123456789ABCDEF" * 2, b"FEDCBA9876543210" * 2)

_ID_RE = re.compile(rb"/ID\s*\[\s*<[0-9A-Fa-f]*>\s*<[0-9A-Fa-f]*>\s*\]")


def _stamp(document: pymupdf.Document, title: str) -> bytes:
    """Serialise a generated PDF reproducibly, and title it.

    Always use this rather than ``set_metadata`` and ``tobytes`` directly. A fixture that
    hashes differently on every run is not a fixture: the emitted front matter carries
    `sha256` of the source file, so TEST_STRATEGY.md §3's golden diff could never pass, and
    the §3 baseline would be comparing runs over different inputs while reporting on the
    pipeline.

    The id is rewritten in the serialised bytes rather than set on the document, because
    PyMuPDF regenerates it at save time and overwrites anything set on the trailer first.
    """
    document.set_metadata({"title": title, "creationDate": FIXED_DATE, "modDate": FIXED_DATE})
    data, count = _ID_RE.subn(FIXED_ID, document.tobytes())
    if count != 1:
        raise AssertionError(f"expected exactly one trailer /ID to normalise, found {count}")
    return data


PageSize = tuple[float, float]


def _rasterise(data: bytes, dpi: int = SCAN_DPI) -> tuple[list[Image.Image], list[PageSize]]:
    """Every page of *data* as a greyscale image, plus each page's size in points.

    The sizes are returned because the page geometry must survive degradation. Scaling an
    image down models a lower capture resolution; the sheet of paper does not shrink.
    """
    document = pymupdf.open("pdf", data)
    try:
        pages, sizes = [], []
        for number in range(document.page_count):
            page = document[number]
            pixmap = page.get_pixmap(dpi=dpi)
            pages.append(Image.open(io.BytesIO(pixmap.tobytes("png"))).convert("L"))
            sizes.append((float(page.rect.width), float(page.rect.height)))
        return pages, sizes
    finally:
        document.close()


def _to_pdf(
    images: list[Image.Image], sizes: list[tuple[float, float]], title: str
) -> bytes:
    """Re-embed page images as an image-only PDF, with no text layer at all.

    No text layer is the point: F06 must route to OCR by rule 1, and a PDF carrying both an
    image and the original text would route to the text layer and never exercise OCR.

    Page size comes from the *source*, never from the degraded image. Deriving it from the
    image would shrink the sheet along with the resolution, so a 0.35 downscale would produce
    a postage stamp rather than a coarse A4 scan — and re-rendering that at 300 dpi yields
    an unreadable page for the wrong reason entirely.
    """
    document = pymupdf.open()
    try:
        for image, (width, height) in zip(images, sizes, strict=True):
            buffer = io.BytesIO()
            image.save(buffer, "PNG")
            page = document.new_page(width=width, height=height)
            page.insert_image(page.rect, stream=buffer.getvalue())
        return _stamp(document, title)
    finally:
        document.close()


@cache
def f06_clean_scan() -> PdfFixture:
    """F06: F01 rasterised at 300 dpi and re-embedded as an image-only PDF.

    Assertion (TEST_STRATEGY.md §1): all pages route ``ocr``; status ``ok``; word error rate
    against ground truth below the bound recorded at baseline time.

    Ground truth is exact because the source document was generated, not found.
    """
    source = f01_born_digital()
    images, sizes = _rasterise(source.data)
    return PdfFixture(
        identifier="F06",
        data=_to_pdf(images, sizes, "Clean Scan"),
        pages=source.pages,
        title="Clean Scan",
    )


@cache
def f07_degraded_scan(degradation: Degradation = F07_DEGRADATION) -> PdfFixture:
    """F07: F06 with noise, blur and skew applied.

    Assertion: pages escalate to vision; no page reaches status ``ok`` with agreement
    < 0.60; every illegible ground-truth region yields either correct text or the illegible
    marker, never a different fluent word.

    The ground truth carried here is still F01's text — that is what the page *says*, however
    badly it now reproduces it, and word error rate is measured against it.
    """
    source = f01_born_digital()
    images, sizes = _rasterise(source.data)
    degraded = [degradation.apply(image) for image in images]
    return PdfFixture(
        identifier="F07",
        data=_to_pdf(degraded, sizes, "Degraded Scan"),
        pages=source.pages,
        title="Degraded Scan",
    )


@cache
def f08_photographed_insert() -> PdfFixture:
    """F08: a photographed page inside an otherwise born-digital PDF.

    Assertion: only the photo page routes away from ``text_layer``; the others are
    unaffected. This is the isolation-of-routing test — routing is per page (PIPELINE.md §3),
    and a document-level decision would fail here while passing every single-route fixture.
    """
    source = f01_born_digital()
    images, sizes = _rasterise(source.data)
    degraded = MILD_DEGRADATION.apply(images[0])

    document = pymupdf.open("pdf", source.data)
    try:
        buffer = io.BytesIO()
        degraded.save(buffer, "PNG")
        width, height = sizes[0]
        page = document.new_page(width=width, height=height)
        page.insert_image(page.rect, stream=buffer.getvalue())
        data = _stamp(document, "Photographed Insert")
    finally:
        document.close()

    # Three pages of ground truth, not two: the appended page is a photograph of page 1,
    # so its true text is page 1's text. Declaring only the source's pages would leave the
    # photographed page unaccounted for, and the §3 word error rate would score a correctly
    # read page as a page of insertions.
    return PdfFixture(
        identifier="F08",
        data=data,
        pages=(*source.pages, source.pages[0]),
        title="Photographed Insert",
    )


@cache
def f09_mixed_document() -> PdfFixture:
    """F09: a concatenation of F01, F06 and F07 pages.

    Assertion: per-page routes match the per-source expectations — "one file, three routes".
    """
    source = f01_born_digital()
    document = pymupdf.open("pdf", source.data)
    try:
        for fixture in (f06_clean_scan(), f07_degraded_scan()):
            other = pymupdf.open("pdf", fixture.data)
            document.insert_pdf(other, from_page=0, to_page=0)
            other.close()
        data = _stamp(document, "Mixed Document")
    finally:
        document.close()

    # Four pages of ground truth. F06's and F07's first pages are both renderings of F01's
    # first page, so that is what they say; see the note in F08 on why the count has to
    # match the document rather than the source.
    return PdfFixture(
        identifier="F09",
        data=data,
        pages=(*source.pages, source.pages[0], source.pages[0]),
        title="Mixed Document",
    )


@cache
def f10b_mis_decoded_over_scan() -> PdfFixture:
    """F10b, in full: a mis-mapped text layer laid **over a good scan**.

    TEST_STRATEGY.md §1 makes two assertions about F10b, and they need different things from
    the file. "Routes `ocr` by rule 3 with `rule_fired` 3" needs only a garbage text layer,
    which `pdfs.f10b_mis_decoded_text_layer` provides with no image to confound the signal.
    "Output derives from OCR, not the garbage layer" needs something for OCR to *read* —
    without a scan underneath there is no recoverable text at all, and the file can only be
    refused.

    So this is the same garbage text layer over F06's clean raster. The two assertions are
    then both testable, and the second one is the interesting half: the text layer is
    perfectly extractable and completely wrong, so a pipeline that quietly preferred it
    would emit fluent nonsense rather than fail.

    The text is drawn in white so it does not obscure the scan it sits on: an invisible-text
    layer over a page image is how a real OCR-under-image PDF is built, and a visible one
    would degrade the very raster OCR has to read.
    """
    scan = f06_clean_scan()
    source = f01_born_digital()

    document = pymupdf.open("pdf", scan.data)
    try:
        # One page only. F06's second page has no text layer and would route by rule 1,
        # which is F06's case, not this one — a fixture for rule 3 should contain nothing
        # that fires a different rule.
        document.delete_pages(range(1, document.page_count))
        page = document[0]
        y = 72.0
        for paragraph in source.pages[0]:
            page.insert_text(
                (72, y), mis_map(paragraph)[:90], fontsize=9, color=(1, 1, 1), overlay=True
            )
            y += 14
        data = _stamp(document, "Mis-decoded Over Scan")
    finally:
        document.close()

    # Ground truth is F01's first page: that is what the scan says, and what OCR must
    # recover in spite of the text layer.
    return PdfFixture(
        identifier="F10b-scan",
        data=data,
        pages=(source.pages[0],),
        title="Mis-decoded Over Scan",
    )


GENERATORS = {
    "F06": f06_clean_scan,
    "F07": f07_degraded_scan,
    "F08": f08_photographed_insert,
    "F09": f09_mixed_document,
    "F10b-scan": f10b_mis_decoded_over_scan,
}
