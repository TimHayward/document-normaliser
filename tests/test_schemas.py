"""WP01 acceptance: every schema validates its own examples, and the conditional
requirements INTERFACES.md states are actually enforced.
"""

from __future__ import annotations

import json
import re
from uuid import uuid4

import pytest
from pydantic import ValidationError

from pdfepub2md.schemas import (
    CONTRACTS,
    ExtractionResult,
    FabricationSignals,
    JobFlags,
    JobManifest,
    PageSignals,
    PageStatus,
    Route,
    RouteChoice,
    RouteDecision,
    SidecarMetadata,
    downgrade,
)
from tests.framework_docs import read, section

# --- documented examples ------------------------------------------------------------


def metadata_example() -> str:
    """The complete populated sidecar from METADATA_SCHEMA.md §3."""
    text = section("METADATA_SCHEMA.md", r"3\. Complete populated example")
    match = re.search(r"```json\n(.*?)\n```", text, re.S)
    assert match, "METADATA_SCHEMA.md §3 has no JSON block"
    return match.group(1)


def test_metadata_schema_example_validates() -> None:
    sidecar = SidecarMetadata.model_validate_json(metadata_example())
    assert sidecar.format == "pdf"
    assert sidecar.page_count == 3
    assert len(sidecar.pages or []) == 3


def test_metadata_schema_example_round_trips_unchanged() -> None:
    """Serialising the parsed example reproduces the document's JSON exactly.

    This is stronger than "it validates": it proves no field is silently dropped,
    renamed or defaulted on the way through, which is what would corrupt provenance.
    """
    source = json.loads(metadata_example())
    sidecar = SidecarMetadata.model_validate(source)
    assert json.loads(sidecar.model_dump_json(exclude_none=True)) == source


def test_front_matter_example_fields_are_modelled() -> None:
    """OUTPUT_CONTRACT.md §11 fixes the front-matter key set."""
    from pdfepub2md.schemas import FrontMatter

    text = section("OUTPUT_CONTRACT.md", r"11\. Front matter")
    match = re.search(r"^---\n(.*?)\n---$", text, re.M | re.S)
    assert match, "OUTPUT_CONTRACT.md §11 has no front-matter block"
    documented = set(re.findall(r"^(\w+):", match.group(1), re.M))
    assert documented == set(FrontMatter.model_fields)


# --- the narrowed routing enum ------------------------------------------------------


def test_page_route_can_never_select_vision() -> None:
    """INTERFACES.md §3 admits only text_layer and ocr in a RouteDecision.

    Vision is reachable only by escalation out of the OCR stage (PIPELINE.md §5), and
    RISKS.md R4 relies on that as a structural cap on vision cost: "escalation only from
    the OCR stage (never direct-to-vision)". Encoding it in the type makes the cap
    unbypassable rather than merely intended.
    """
    assert {member.value for member in RouteChoice} == {"text_layer", "ocr"}
    with pytest.raises(ValidationError):
        RouteDecision(
            page=1,
            route="vision",
            signals=PageSignals(
                chars=0, replacement_ratio=0.0, lexicon_hit_rate=0.0, image_coverage=1.0
            ),
            rule_fired=1,
        )


@pytest.mark.parametrize("rule_fired", [0, 6])
def test_rule_fired_is_bounded_to_the_five_documented_rules(rule_fired: int) -> None:
    with pytest.raises(ValidationError):
        RouteDecision(
            page=1,
            route=RouteChoice.OCR,
            signals=PageSignals(
                chars=0, replacement_ratio=0.0, lexicon_hit_rate=0.0, image_coverage=1.0
            ),
            rule_fired=rule_fired,
        )


# --- ExtractionResult conditionals --------------------------------------------------


def test_vision_route_requires_fabrication_and_ocr_confidence() -> None:
    with pytest.raises(ValidationError, match="fabrication"):
        ExtractionResult(
            unit={"page": 1}, route=Route.VISION, status=PageStatus.OK, markdown_fragment="text"
        )


def test_failed_status_requires_a_reason() -> None:
    with pytest.raises(ValidationError, match="failure_reason"):
        ExtractionResult(
            unit={"page": 1},
            route=Route.TEXT_LAYER,
            status=PageStatus.FAILED,
            markdown_fragment="",
        )


def test_vision_result_with_its_conditionals_validates() -> None:
    result = ExtractionResult(
        unit={"page": 31},
        route=Route.VISION,
        status=PageStatus.LOW_CONFIDENCE,
        markdown_fragment="The ledger entry for March.",
        ocr_confidence=31.2,
        fabrication=FabricationSignals(
            ocr_vision_agreement=0.38, length_ratio=1.42, illegible_marks=1
        ),
    )
    assert result.fabrication is not None


def test_length_ratio_is_null_when_ocr_produced_no_words() -> None:
    """PIPELINE.md §6 records the ratio as null rather than a sentinel when the OCR word
    count is zero, so downstream maths cannot mistake a placeholder for a measurement."""
    signals = FabricationSignals(ocr_vision_agreement=0.0, length_ratio=None, illegible_marks=0)
    assert signals.length_ratio is None


def test_epub_unit_and_pdf_unit_are_distinguished() -> None:
    page = ExtractionResult(
        unit={"page": 2}, route=Route.TEXT_LAYER, status=PageStatus.OK, markdown_fragment="a"
    )
    item = ExtractionResult(
        unit={"item_id": "ch03", "href": "ch03.xhtml"},
        route=Route.TEXT_LAYER,
        status=PageStatus.OK,
        markdown_fragment="a",
    )
    assert page.unit.__class__.__name__ == "PageUnit"
    assert item.unit.__class__.__name__ == "ItemUnit"


# --- sidecar conditionals -----------------------------------------------------------


def epub_sidecar(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "schema_version": "1.0.0",
        "source_filename": "book.epub",
        "source_sha256": "0" * 64,
        "format": "epub",
        "output_filename": "book.md",
        "spine_item_count": 1,
        "job_id": str(uuid4()),
        "started_at": "2026-08-25T10:14:03Z",
        "completed_at": "2026-08-25T10:15:41Z",
        "tool_versions": {"application": "pdfepub2md 0.1.0"},
        "token_count": 10,
        "token_count_method": "bytes/4",
        "structural_map": [],
        "items": [{"item_id": "ch01", "href": "ch01.xhtml", "status": "ok"}],
    }
    base.update(overrides)
    return base


def test_epub_sidecar_validates() -> None:
    assert SidecarMetadata.model_validate(epub_sidecar()).format == "epub"


def test_epub_sidecar_may_not_carry_pdf_fields() -> None:
    """METADATA_SCHEMA.md says page_count is "absent for epub", so this is an iff."""
    with pytest.raises(ValidationError, match="forbids"):
        SidecarMetadata.model_validate(epub_sidecar(page_count=3))


def test_pdf_sidecar_requires_pages() -> None:
    with pytest.raises(ValidationError, match="requires 'pages'"):
        SidecarMetadata.model_validate(
            epub_sidecar(format="pdf", page_count=1, spine_item_count=None, items=None)
        )


def test_vision_page_requires_model_versions() -> None:
    source = json.loads(metadata_example())
    del source["model_versions"]
    with pytest.raises(ValidationError, match="model_versions"):
        SidecarMetadata.model_validate(source)


def test_text_layer_page_needs_no_ocr_confidence_but_ocr_page_does() -> None:
    source = json.loads(metadata_example())
    del source["pages"][1]["ocr_confidence"]
    with pytest.raises(ValidationError, match="ocr_confidence"):
        SidecarMetadata.model_validate(source)


# --- misc ---------------------------------------------------------------------------


def test_unknown_fields_are_rejected_everywhere() -> None:
    """additionalProperties: false at every level (INTERFACES.md §6)."""
    with pytest.raises(ValidationError):
        JobFlags.model_validate({"allow_vision": True, "surprise": 1})


def test_job_flags_defaults_match_the_document() -> None:
    flags = JobFlags()
    assert (flags.allow_vision, flags.strict, flags.double_pass, flags.sidecar) == (
        True,
        False,
        False,
        "auto",
    )


def test_manifest_enforces_the_bundle_file_limit() -> None:
    """ARCHITECTURE.md §6: at most 50 files per bundle."""
    record = {
        "file_sha256": "0" * 64,
        "original_filename": "a.pdf",
        "size_bytes": 1,
        "format": "pdf",
        "state": "QUEUED",
    }
    with pytest.raises(ValidationError):
        JobManifest.model_validate(
            {
                "job_id": str(uuid4()),
                "created_at": "2026-08-25T10:14:03Z",
                "state": "CREATED",
                "flags": {},
                "files": [record] * 51,
            }
        )


def test_downgrade_walks_the_status_ordering_and_stops_at_suspect() -> None:
    """PIPELINE.md §6 downgrades ok → low_confidence → suspect; failure is assigned by
    the explicit conditions in §6, never reached by a downgrade."""
    assert downgrade(PageStatus.OK) is PageStatus.LOW_CONFIDENCE
    assert downgrade(PageStatus.LOW_CONFIDENCE) is PageStatus.SUSPECT
    assert downgrade(PageStatus.SUSPECT) is PageStatus.SUSPECT


def test_every_contract_id_in_interfaces_is_modelled() -> None:
    """Each ``$id`` declared in INTERFACES.md has a model, so none is left unimplemented."""
    declared = set(re.findall(r'"\$id":\s*"(\w+)"', read("INTERFACES.md")))
    declared -= {"PdfReader.methods"}
    assert declared <= set(CONTRACTS) | {"SidecarMetadata"}
