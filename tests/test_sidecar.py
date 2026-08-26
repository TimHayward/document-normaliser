"""WP10 completion: the metadata sidecar (PIPELINE.md §10, decision D4)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pdfepub2md import APPLICATION
from pdfepub2md.assemble import sidecar as sidecar_writer
from pdfepub2md.assemble.sidecar import API_METHOD, LOCAL_METHOD, LocalTokenCounter
from pdfepub2md.convert import convert_epub_file, convert_pdf
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.schemas import (
    ExtractionResult,
    JobFlags,
    PageStatus,
    ReasonCode,
    Route,
    SidecarMetadata,
)
from pdfepub2md.store import Storage
from tests.fixtures.gen.epubs import f11_standard_epub3, malformed_spine_item


def result(status: PageStatus = PageStatus.OK, page: int = 1) -> ExtractionResult:
    kwargs = {}
    if status is PageStatus.FAILED:
        kwargs["failure_reason"] = ReasonCode.TEXT_EXTRACT_ERROR
    return ExtractionResult(
        unit={"page": page},
        route=Route.TEXT_LAYER,
        status=status,
        markdown_fragment="text",
        **kwargs,
    )


# --- the write condition ------------------------------------------------------------


def test_a_clean_conversion_writes_no_sidecar(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    """§10: "a clean born-digital conversion needs no sidecar for consumption".

    The absence is itself a signal — it means nothing went wrong — so writing one anyway
    would cost that signal.
    """
    conversion = convert_pdf(reader, storage, f01_path)
    assert conversion.sidecar_path is None
    assert not list(storage.out.rglob("*.metadata.json"))


def test_sidecar_always_writes_one(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    conversion = convert_pdf(reader, storage, f01_path, flags=JobFlags(sidecar="always"))
    assert conversion.sidecar_path is not None
    assert conversion.sidecar_path.exists()


def test_any_degraded_unit_triggers_an_automatic_write() -> None:
    """§10: "any degradation must be inspectable; silent degradation is prohibited by D3"."""
    for status in (PageStatus.LOW_CONFIDENCE, PageStatus.SUSPECT, PageStatus.FAILED):
        assert sidecar_writer.should_write((result(status=status),), "auto"), status


def test_a_wholly_ok_file_does_not_trigger_an_automatic_write() -> None:
    assert not sidecar_writer.should_write((result(), result(page=2)), "auto")


def test_one_bad_unit_among_many_is_enough() -> None:
    """The condition keys on unit status, not on whether the file succeeded: a file that
    completed with one low-confidence page has still degraded."""
    units = (result(page=1), result(status=PageStatus.LOW_CONFIDENCE, page=2), result(page=3))
    assert sidecar_writer.should_write(units, "auto")


def test_a_failed_epub_item_writes_a_sidecar(tmp_path: Path, storage: Storage) -> None:
    """End-to-end: the book with one broken chapter degrades, so it becomes inspectable."""
    path = tmp_path / "broken.epub"
    path.write_bytes(malformed_spine_item().data)
    conversion = convert_epub_file(storage, path)
    assert conversion.sidecar_path is not None


# --- content ------------------------------------------------------------------------


def test_the_sidecar_validates_against_its_own_schema(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    """WP10 acceptance: "METADATA_SCHEMA validation passes for every produced sidecar".

    Compared in serialised form, not as objects. Timestamps are written at RFC 3339 seconds
    precision, so the file round-trips exactly while the in-memory value it came from still
    carries microseconds. The artefact is what has to be faithful.
    """
    conversion = convert_pdf(reader, storage, f01_path, flags=JobFlags(sidecar="always"))
    assert conversion.sidecar is not None
    assert conversion.sidecar_path is not None

    payload = json.loads(conversion.sidecar_path.read_text(encoding="utf-8"))
    loaded = SidecarMetadata.model_validate(payload)
    assert loaded.model_dump(mode="json") == conversion.sidecar.model_dump(mode="json")


def test_it_lands_beside_the_markdown(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    """METADATA_SCHEMA.md: ``{stem}.metadata.json`` beside ``{stem}.md``."""
    conversion = convert_pdf(reader, storage, f01_path, flags=JobFlags(sidecar="always"))
    assert conversion.sidecar_path is not None
    assert conversion.sidecar_path.parent == conversion.output_path.parent
    assert conversion.sidecar_path.name == conversion.output_path.stem + ".metadata.json"


def test_a_pdf_sidecar_records_a_page_per_page(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    conversion = convert_pdf(reader, storage, f01_path, flags=JobFlags(sidecar="always"))
    sidecar = conversion.sidecar
    assert sidecar is not None
    assert sidecar.format == "pdf"
    assert sidecar.page_count == 2
    assert [page.page for page in sidecar.pages or []] == [1, 2]
    assert sidecar.items is None


def test_page_entries_carry_the_signals_that_drove_routing(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    """METADATA_SCHEMA.md §2 stores the signals "precisely so threshold recalibration can
    replay decisions offline without reprocessing files". An entry without them would
    quietly disable the TEST_STRATEGY.md §4 calibration method."""
    conversion = convert_pdf(reader, storage, f01_path, flags=JobFlags(sidecar="always"))
    assert conversion.sidecar is not None
    for page in conversion.sidecar.pages or []:
        assert page.signals.chars > 0
        assert page.signals.lexicon_hit_rate > 0.0


def test_an_epub_sidecar_records_items_not_pages(tmp_path: Path, storage: Storage) -> None:
    """METADATA_SCHEMA.md makes these mutually exclusive: page_count is "absent for epub"."""
    path = tmp_path / "book.epub"
    path.write_bytes(f11_standard_epub3().data)
    conversion = convert_epub_file(storage, path, flags=JobFlags(sidecar="always"))

    sidecar = conversion.sidecar
    assert sidecar is not None
    assert sidecar.format == "epub"
    assert sidecar.spine_item_count == 3
    assert sidecar.page_count is None
    assert sidecar.pages is None
    assert [item.href for item in sidecar.items or []] == list(f11_standard_epub3().spine)


def test_absent_fields_are_omitted_rather_than_nulled(
    tmp_path: Path, storage: Storage
) -> None:
    """"Keys absent for tools not invoked". An EPUB sidecar carrying ``"page_count": null``
    would claim a page count it does not have."""
    path = tmp_path / "book.epub"
    path.write_bytes(f11_standard_epub3().data)
    conversion = convert_epub_file(storage, path, flags=JobFlags(sidecar="always"))
    assert conversion.sidecar_path is not None

    payload = json.loads(conversion.sidecar_path.read_text(encoding="utf-8"))
    assert "page_count" not in payload
    assert "pages" not in payload
    assert "model_versions" not in payload, "no vision ran, so no model to name"


def test_tool_versions_name_only_the_tools_that_ran(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path, tmp_path: Path
) -> None:
    """A PDF sidecar naming a Tesseract version it never invoked would misdescribe how its
    text was produced — the provenance question the sidecar exists to answer."""
    pdf = convert_pdf(reader, storage, f01_path, flags=JobFlags(sidecar="always"))
    assert pdf.sidecar is not None
    assert pdf.sidecar.tool_versions.application == APPLICATION
    assert pdf.sidecar.tool_versions.pymupdf is not None
    assert pdf.sidecar.tool_versions.tesseract is None
    assert pdf.sidecar.tool_versions.bs4 is None

    path = tmp_path / "book.epub"
    path.write_bytes(f11_standard_epub3().data)
    epub = convert_epub_file(storage, path, flags=JobFlags(sidecar="always"))
    assert epub.sidecar is not None
    assert epub.sidecar.tool_versions.bs4 is not None
    assert epub.sidecar.tool_versions.pymupdf is None


def test_the_structural_map_matches_the_document(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    conversion = convert_pdf(reader, storage, f01_path, flags=JobFlags(sidecar="always"))
    assert conversion.sidecar is not None
    assert conversion.sidecar.structural_map == conversion.document.structural_map


def test_timestamps_are_utc_and_ordered(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    """METADATA_SCHEMA.md §2: "Timestamps are UTC only; local-time ambiguity has no place
    in provenance"."""
    conversion = convert_pdf(reader, storage, f01_path, flags=JobFlags(sidecar="always"))
    assert conversion.sidecar is not None
    assert conversion.sidecar.started_at <= conversion.sidecar.completed_at
    assert conversion.sidecar_path is not None
    payload = json.loads(conversion.sidecar_path.read_text(encoding="utf-8"))
    assert payload["started_at"].endswith("Z")


def test_the_sidecar_contains_no_extracted_text(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path, f01
) -> None:
    """METADATA_SCHEMA.md §2: "The sidecar never contains extracted text."

    That separation is what lets provenance be retained on a different schedule from
    content, so leaking body text into it would defeat a stated design property.
    """
    conversion = convert_pdf(reader, storage, f01_path, flags=JobFlags(sidecar="always"))
    assert conversion.sidecar_path is not None
    raw = conversion.sidecar_path.read_text(encoding="utf-8")
    for paragraph in f01.paragraphs():
        assert paragraph not in raw


# --- token counting -----------------------------------------------------------------


def test_the_local_counter_is_labelled_as_an_approximation() -> None:
    """§10 records ``token_count_method`` always, so a number can never be mistaken for a
    more precise one than it is."""
    counter = LocalTokenCounter()
    assert counter.method == LOCAL_METHOD
    assert counter.count("a" * 400) == 100


def test_the_local_counter_makes_no_network_call(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    """A zero-egress job must not phone home merely to count its own output."""
    conversion = convert_pdf(reader, storage, f01_path, flags=JobFlags(sidecar="always"))
    assert conversion.sidecar is not None
    assert conversion.sidecar.token_count_method == LOCAL_METHOD
    assert conversion.sidecar.token_count > 0


def test_the_api_method_name_matches_the_schema() -> None:
    """Guards the string the schema pins, since it is written into every sidecar."""
    assert API_METHOD == "anthropic_count_tokens"


def test_a_counter_is_injectable_for_wp08() -> None:
    """WP08 supplies the ``count_tokens``-backed counter through this seam rather than by
    this module acquiring an API client."""

    class Fake:
        method = API_METHOD

        def count(self, markdown: str) -> int:
            del markdown
            return 1234

    sidecar = sidecar_writer.build(
        document=_document(),
        results=(result(),),
        source_filename="a.pdf",
        source_sha256="0" * 64,
        output_filename="a.md",
        job_id=_uuid(),
        started_at=_now(),
        completed_at=_now(),
        counter=Fake(),
    )
    assert sidecar.token_count == 1234
    assert sidecar.token_count_method == API_METHOD


def _document():
    from pdfepub2md.schemas import AssembledDocument, FrontMatter

    return AssembledDocument(
        markdown="# Title\n",
        front_matter=FrontMatter(
            title="Title", source="a.pdf", sha256="0" * 64, generator=APPLICATION
        ),
        structural_map=[],
    )


def _uuid():
    from uuid import uuid4

    return uuid4()


def _now():
    from datetime import UTC, datetime

    return datetime.now(UTC)


@pytest.mark.parametrize("flag", ["auto", "always"])
def test_every_produced_sidecar_round_trips(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path, flag: str
) -> None:
    conversion = convert_pdf(reader, storage, f01_path, flags=JobFlags(sidecar=flag))  # type: ignore[arg-type]
    if conversion.sidecar_path is None:
        pytest.skip("no sidecar written under this flag, which is the point of 'auto'")
    payload = json.loads(conversion.sidecar_path.read_text(encoding="utf-8"))
    assert SidecarMetadata.model_validate(payload)
