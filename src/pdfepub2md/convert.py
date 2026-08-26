"""The single-file conversion path, from source PDF to emitted Markdown.

This is the M1 vertical slice: intake → inventory → route → text extract → assemble →
emit. The orchestrator, queue and API of WP03/WP04 will drive these same stages per file;
this module exists so the pipeline is runnable and testable before that machinery lands.

All three routes are wired. Pages routed ``text_layer`` are extracted directly; pages
routed ``ocr`` go through PIPELINE.md §5 and escalate to §6 only when §5 says to; a page
routed to OCR with nothing on it emits its anchor and nothing else.

One case still refuses rather than degrading: a scanned page with no OCR engine installed.
No :class:`~pdfepub2md.schemas.ReasonCode` means "this deployment lacks a prerequisite",
and the nearest one — ``vision_disabled`` — would tell the user they had switched egress
off when they had not. Emitting a document that silently omits half a scanned book, or
blaming a setting nobody touched, is the silent degradation D3 exists to prevent.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from pdfepub2md.assemble import sidecar as sidecar_writer
from pdfepub2md.assemble.assemble import DocumentIdentity, assemble
from pdfepub2md.assemble.emit import emit, sanitise_stem
from pdfepub2md.epub.container import DrmProtected, EpubContainer, EpubError
from pdfepub2md.epub.convert import convert_epub
from pdfepub2md.extract.headings import measure
from pdfepub2md.extract.ocr import RENDER_DPI, OcrEngine
from pdfepub2md.extract.scanned import convert_scanned_page
from pdfepub2md.extract.text_layer import extract_page
from pdfepub2md.extract.vision import VisionClient
from pdfepub2md.pdf.inventory import take_inventory
from pdfepub2md.pdf.reader import Block, PdfReader
from pdfepub2md.pdf.route import DEFAULT_THRESHOLDS, RoutingThresholds
from pdfepub2md.pdf.signals import Lexicon, default_lexicon
from pdfepub2md.schemas import (
    AssembledDocument,
    ExtractionResult,
    JobFlags,
    ModelVersions,
    PageSignals,
    PageStatus,
    Route,
    RouteChoice,
    SidecarMetadata,
    ToolVersions,
)
from pdfepub2md.store import Storage, Workspace, write_blob_from_path


class UnsupportedRoute(Exception):
    """A page needs OCR, but no engine is available to provide it."""

    def __init__(self, pages: tuple[int, ...], warnings: tuple[str, ...] = ()) -> None:
        self.pages = pages
        self.warnings = warnings
        """Carried through the refusal deliberately. A document refused because its text
        layer is mis-decoded or in an unsupported language is exactly the case where
        ``lexicon_coverage_low`` explains *why*, and losing it here would leave the user
        with a refusal and no cause."""
        listed = ", ".join(str(page) for page in pages)
        super().__init__(
            f"pages {listed} need the OCR route, but no OCR engine is available. "
            "Install Tesseract 5.3+ and put it on PATH (ARCHITECTURE.md §5). Their text "
            "layer is missing or unusable, so extracting them through the text-layer "
            "path would produce nothing or garbage."
        )


@dataclass(frozen=True, slots=True)
class ConversionResult:
    output_path: Path
    document: AssembledDocument
    results: tuple[ExtractionResult, ...]
    file_sha256: str
    warnings: tuple[str, ...] = ()
    """Non-fatal conditions, carried into the sidecar's ``warnings`` array."""

    sidecar: SidecarMetadata | None = None
    sidecar_path: Path | None = None
    """Written per PIPELINE.md §10's condition. ``None`` means the conversion was clean
    *and* the job did not ask for one — the sidecar's absence is itself a signal."""


def convert_pdf(
    reader: PdfReader,
    storage: Storage,
    source: Path,
    flags: JobFlags | None = None,
    password: str | None = None,
    lexicon: Lexicon | None = None,
    thresholds: RoutingThresholds = DEFAULT_THRESHOLDS,
    ocr_engine: OcrEngine | None = None,
    vision_client: VisionClient | None = None,
    original_name: str | None = None,
) -> ConversionResult:
    """Convert one PDF end to end.

    *original_name* is the filename the user uploaded. It matters because the service path
    converts from the content-addressed blob, whose name is the SHA — without it the
    emitted document would name its own hash as its ``source``, which OUTPUT_CONTRACT.md
    §11 defines as "original-filename.pdf", and the output file would be named after the
    hash too.

    One vocabulary serves both consumers: *lexicon* decides routing rule 3 directly, and
    its wordlist is handed to de-hyphenation, where OUTPUT_CONTRACT.md §8 also admits "the
    joined word appears in a reference wordlist". The rules differ but the vocabulary need
    not (RISKS.md R8).

    With no *ocr_engine*, a PDF containing scanned pages raises :class:`UnsupportedRoute`
    rather than emitting a document missing half its content. With one, pages route through
    PIPELINE.md §5 and escalate to §6 only when §5 says to.
    """
    flags = flags or JobFlags()
    lexicon = default_lexicon() if lexicon is None else lexicon
    name = original_name or source.name
    started_at = datetime.now(UTC)
    blob = write_blob_from_path(storage, source)

    doc = reader.open(source, password)
    try:
        inventory = take_inventory(reader, doc, thresholds, lexicon)
        numbers = range(1, inventory.page_count + 1)
        pages = [reader.page_blocks(doc, number) for number in numbers]
        sizes = [reader.page_size(doc, number) for number in numbers]

        scanned = tuple(
            number
            for number in numbers
            if inventory.route_for(number).route is RouteChoice.OCR
            and not _is_blank(pages[number - 1])
        )
        if scanned and ocr_engine is None:
            # No engine installed. Refusing is honest: no ReasonCode means "this deployment
            # lacks a prerequisite", and the nearest one — vision_disabled — would tell the
            # user they had switched egress off when they had not.
            raise UnsupportedRoute(scanned, inventory.warnings)

        # Rendered while the document is open, and retained per §5 so an escalation does not
        # have to rasterise the page a second time.
        renders = {
            number: _render(reader, doc, storage, blob.sha256, number) for number in scanned
        }
    finally:
        reader.close(doc)

    scale = measure(pages)
    results: list[ExtractionResult] = []
    model: str | None = None
    prompt_version: str | None = None

    for number in numbers:
        if inventory.route_for(number).route is RouteChoice.TEXT_LAYER:
            results.append(extract_page(number, pages[number - 1], sizes[number - 1], scale))
            continue
        if number not in renders:
            # Routed to OCR by rule 1 with nothing on the page: §5 emits the anchor only.
            results.append(_blank_page(number))
            continue

        outcome = convert_scanned_page(
            number,
            renders[number],
            ocr_engine,  # type: ignore[arg-type]  # renders is empty when the engine is None
            image_coverage=inventory.signals[number - 1].image_coverage,
            vision=vision_client,
            allow_vision=flags.allow_vision,
            strict=flags.strict,
            double_pass=flags.double_pass,
            context=_continuity(results),
        )
        results.append(outcome.result)
        if outcome.used_vision and outcome.model:
            model, prompt_version = outcome.model, outcome.prompt_version

    identity = DocumentIdentity(
        title=inventory.title or Path(name).stem,
        source=name,
        sha256=blob.sha256,
        pages=inventory.page_count,
    )
    document = assemble(results, identity, wordlist=lexicon.wordlist)

    stem = sanitise_stem(name)
    output_path = emit(storage, blob.sha256, stem, document)
    return _finish(
        storage=storage,
        source=source,
        original_name=name,
        stem=stem,
        blob_sha=blob.sha256,
        document=document,
        results=tuple(results),
        flags=flags,
        started_at=started_at,
        warnings=inventory.warnings,
        signals=inventory.signals,
        versions=sidecar_writer.tool_versions(
            pymupdf=_reader_version(reader),
            tesseract=_engine_version(ocr_engine) if renders else None,
        ),
        model_versions=(
            ModelVersions(vision_model=model, prompt_version=prompt_version or "")
            if model
            else None
        ),
        output_path=output_path,
    )


def _render(
    reader: PdfReader, doc: object, storage: Storage, file_sha: str, page: int
) -> bytes:
    """Rasterise a page and retain it, per PIPELINE.md §5.

    §5 keeps the render "for possible escalation" so the vision path does not re-rasterise.
    ARCHITECTURE.md §7 then makes deleting these a hard requirement — they may carry the most
    sensitive rendering of user content — which the lifecycle task in WP02 owns.
    """
    image = reader.render_png(doc, page, dpi=RENDER_DPI)  # type: ignore[arg-type]
    Workspace(storage).store_render(file_sha, page, image)
    return image


def _continuity(results: list[ExtractionResult]) -> str | None:
    """The previous page’s final sentence, which PIPELINE.md §6 passes for continuity.

    Only from a page that was read successfully: handing the model the tail of a page that
    failed, or of one already marked suspect, would feed doubtful text back in as context.
    """
    for previous in reversed(results):
        if previous.status is not PageStatus.OK or not previous.markdown_fragment.strip():
            continue
        tail = previous.markdown_fragment.strip().split("\n")[-1]
        return tail[-300:]
    return None


def _engine_version(engine: OcrEngine | None) -> str | None:
    if engine is None:
        return None
    version = getattr(engine, "tool_version", "")
    # tool_version reads "tesseract 5.3.4"; the sidecar field wants the bare version.
    return version.split(" ", 1)[1] if " " in version else (version or None)


def _reader_version(reader: PdfReader) -> str | None:
    """The PDF library version for ``tool_versions.pymupdf``.

    Read off the reader rather than imported, because the R1 seam means the backing library
    is swappable and the sidecar must name whichever one actually ran.
    """
    version = getattr(reader, "library_version", None)
    return str(version) if version else None


def _finish(
    *,
    storage: Storage,
    source: Path,
    original_name: str,
    stem: str,
    blob_sha: str,
    document: AssembledDocument,
    results: tuple[ExtractionResult, ...],
    flags: JobFlags,
    started_at: datetime,
    warnings: tuple[str, ...],
    signals: tuple[PageSignals, ...],
    versions: ToolVersions,
    output_path: Path,
    model_versions: ModelVersions | None = None,
    job_id: UUID | None = None,
) -> ConversionResult:
    """Build and conditionally write the sidecar, then package the result.

    Shared by both routes so PIPELINE.md §10's write condition has exactly one
    implementation — a PDF and an EPUB must agree on when degradation is worth recording.

    ``job_id`` is minted per conversion until WP04 owns real jobs. A CLI run genuinely is a
    one-file job, so this is accurate rather than a placeholder.
    """
    sidecar = sidecar_writer.build(
        document=document,
        results=results,
        source_filename=original_name,
        source_sha256=blob_sha,
        output_filename=output_path.name,
        job_id=job_id or uuid4(),
        started_at=started_at,
        completed_at=datetime.now(UTC),
        signals=signals,
        tool_versions=versions,
        model_versions=model_versions,
        warnings=warnings,
    )

    sidecar_path = None
    if sidecar_writer.should_write(results, flags.sidecar):
        sidecar_path = sidecar_writer.write(storage, blob_sha, stem, sidecar)

    return ConversionResult(
        output_path=output_path,
        document=document,
        results=results,
        file_sha256=blob_sha,
        warnings=warnings,
        sidecar=sidecar,
        sidecar_path=sidecar_path,
    )


def convert_epub_file(
    storage: Storage,
    source: Path,
    wordlist: frozenset[str] = frozenset(),
    flags: JobFlags | None = None,
    original_name: str | None = None,
) -> ConversionResult:
    """Convert one EPUB end to end (PIPELINE.md §7).

    No lexicon or thresholds: routing exists to decide whether a PDF's text layer can be
    trusted, and an EPUB has no such question — §7 calls its text authoritative. The
    wordlist still reaches de-hyphenation, where OUTPUT_CONTRACT.md §8 applies to every
    route alike.

    ARCHITECTURE.md §8: EPUB content never leaves the system. There is no vision path here
    to escalate to, so a zero-egress guarantee is structural rather than a setting.
    """
    flags = flags or JobFlags()
    name = original_name or source.name
    started_at = datetime.now(UTC)
    blob = write_blob_from_path(storage, source)
    book = convert_epub(source)

    identity = DocumentIdentity(
        title=book.title or Path(name).stem,
        source=name,
        sha256=blob.sha256,
        pages=None,  # §11 emits `pages` for PDF only.
    )
    document = assemble(list(book.results), identity, wordlist=wordlist)

    stem = sanitise_stem(name)
    output_path = emit(storage, blob.sha256, stem, document)
    return _finish(
        storage=storage,
        source=source,
        original_name=name,
        stem=stem,
        blob_sha=blob.sha256,
        document=document,
        results=book.results,
        flags=flags,
        started_at=started_at,
        warnings=book.warnings,
        signals=(),  # An EPUB has no routing signals; §7 has no routing decision to make.
        versions=sidecar_writer.tool_versions(bs4=sidecar_writer.bs4_version()),
        output_path=output_path,
    )


def convert_file(
    reader: PdfReader,
    storage: Storage,
    source: Path,
    flags: JobFlags | None = None,
    password: str | None = None,
    lexicon: Lexicon | None = None,
    thresholds: RoutingThresholds = DEFAULT_THRESHOLDS,
    wordlist: frozenset[str] | None = None,
    ocr_engine: OcrEngine | None = None,
    vision_client: VisionClient | None = None,
    original_name: str | None = None,
) -> ConversionResult:
    """Dispatch on sniffed format, as PIPELINE.md §1 does at intake.

    The extension is not consulted: F15 is a truncated file with a ``.pdf`` extension, and
    §1 sniffs magic bytes precisely because the name is user-supplied and unreliable.

    The OCR engine and vision client reach the PDF path only. §7 gives EPUB neither: its
    text is authoritative, so there is nothing to recognise and nothing to escalate — which
    is also why ARCHITECTURE.md §8 can state that EPUB content never leaves the system.
    """
    if is_epub(source):
        words = wordlist if wordlist is not None else (lexicon or default_lexicon()).wordlist
        return convert_epub_file(
            storage, source, wordlist=words, flags=flags, original_name=original_name
        )
    return convert_pdf(
        reader,
        storage,
        source,
        flags=flags,
        password=password,
        lexicon=lexicon,
        thresholds=thresholds,
        ocr_engine=ocr_engine,
        vision_client=vision_client,
        original_name=original_name,
    )


def is_epub(source: Path) -> bool:
    """Whether *source* sniffs as an OCF container (PIPELINE.md §1).

    A zip whose ``mimetype`` member reads ``application/epub+zip``. A DRM-protected EPUB
    still sniffs as one — it must, or it would be rejected as an unknown type instead of
    with the ``drm_protected`` reason F13 requires.
    """
    try:
        with EpubContainer(source) as container:
            return container.is_epub
    except DrmProtected:
        return True
    except EpubError:
        return False


def _is_blank(blocks: tuple[Block, ...]) -> bool:
    """Whether a page would render empty.

    PIPELINE.md §5 tests the rendered image; this tests its structural precondition — a
    page carrying no text and no image blocks has nothing to rasterise. That is sound in
    one direction only, which is the safe one: every page it calls blank truly is blank,
    while a page that is visually blank but structurally not (white-on-white text, a blank
    scan) is left for the real render check in WP07.
    """
    return not any(block.lines or not block.is_text for block in blocks)


def _blank_page(page: int) -> ExtractionResult:
    """PIPELINE.md §5: an empty render emits the anchor only, at status ``ok``.

    F18 asserts this and adds that anchor numbering stays physical — page 4 is still
    called page 4 even though pages 2 and 3 contributed no text.
    """
    return ExtractionResult(
        unit={"page": page},
        route=Route.OCR,
        status=PageStatus.OK,
        markdown_fragment="",
        ocr_confidence=0.0,
    )
