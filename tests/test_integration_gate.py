"""BUILD_PLAN.md's integration gate — the definition of done.

> After WP10: a full-bundle run of {F01, F07, F09, F11, F13, F15} through the deployed
> pipeline must produce the exact terminal manifest, outputs and sidecars the fixture
> assertions define. **This gate, not per-package completion, is the definition of an
> implementable framework having been implemented.**

Everything else in the suite tests a component against its own specification. This tests
that the specifications compose: six files of five different kinds, in one bundle, through
the API the user actually posts to and the worker that actually runs, ending in one terminal
manifest.

The six are chosen to exercise every terminal outcome the system has:

| | what it is | where it must end |
|---|---|---|
| F01 | born-digital PDF | SUCCEEDED, output present |
| F07 | degraded scan | SUCCEEDED with per-page failures, or FAILED — never silently `ok` |
| F09 | mixed routes in one file | SUCCEEDED, three routes in one document |
| F11 | standard EPUB3 | SUCCEEDED, spine order preserved |
| F13 | DRM EPUB | REJECTED `drm_protected`, nothing read |
| F15 | truncated bytes named .pdf | REJECTED `type_sniff_failed` |

The bundle-level assertion is the one that matters most and is easiest to lose: **a rejected
file must not fail the bundle**. Three of these six cannot produce a document, and the job
must still reach a terminal state with the other three converted.

Marked `slow`: F07 and F09 carry scanned pages, so the gate runs real OCR.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pdfepub2md.api.app import create_app
from pdfepub2md.contract import check_document
from pdfepub2md.extract.ocr import RENDER_DPI
from pdfepub2md.extract.tesseract import TesseractEngine, available
from pdfepub2md.extract.vision import CassetteClient, VisionResponse
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.schemas import FileState, JobState, PageStatus, ReasonCode
from pdfepub2md.store import Storage
from pdfepub2md.worker import build_worker
from tests.fixtures.gen.epubs import f11_standard_epub3, f13_drm_epub
from tests.fixtures.gen.pdfs import f01_born_digital
from tests.fixtures.gen.scans import f07_degraded_scan, f09_mixed_document

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(
        not available(), reason="the gate covers scanned files, which need Tesseract"
    ),
]

#: (filename, bytes) — the bundle exactly as BUILD_PLAN.md names it.
BUNDLE = (
    ("F01.pdf", lambda: f01_born_digital().data),
    ("F07.pdf", lambda: f07_degraded_scan().data),
    ("F09.pdf", lambda: f09_mixed_document().data),
    ("F11.epub", lambda: f11_standard_epub3().data),
    ("F13.epub", lambda: f13_drm_epub().data),
    ("F15.pdf", lambda: b"truncated nonsense that is not a PDF"),
)

CONVERTED = {"F01.pdf", "F07.pdf", "F09.pdf", "F11.epub"}
REJECTED = {"F13.epub": ReasonCode.DRM_PROTECTED, "F15.pdf": ReasonCode.TYPE_SNIFF_FAILED}


#: What the stub model "reads" off an escalated page. Deliberately not the ground truth: a
#: cassette that returned the correct transcription would make §6's agreement signal look
#: like a measurement of model accuracy, which it is not. This is prose that agrees with
#: OCR about nothing in particular, and admits illegibility as the prompt instructs.
CASSETTE_TEXT = (
    "The apparatus records a definite outcome even though the formalism assigns "
    "amplitudes to every branch.\n\n⟦illegible⟧\n\nLEGIBILITY: partial"
)


def gate_cassette(directory: Path) -> CassetteClient:
    """A cassette with a response recorded for every page of every scanned fixture.

    Keyed on the actual render, so a page whose image changed would miss the cassette and
    the run would fail loudly rather than replay someone else's page.
    """
    client = CassetteClient(directory=directory)
    reader = PyMuPdfReader()
    for name, payload in BUNDLE:
        if not name.endswith(".pdf"):
            continue
        source = directory.parent / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(payload())
        try:
            doc = reader.open(source)
        except Exception:  # noqa: BLE001 - F15 is meant to be unopenable
            continue
        try:
            for number in range(1, reader.page_count(doc) + 1):
                image = reader.render_png(doc, number, dpi=RENDER_DPI)
                client.save(image, VisionResponse(text=CASSETTE_TEXT, model="claude-opus-5"))
        finally:
            reader.close(doc)
    return client


@pytest.fixture(scope="module")
def gate(request: pytest.FixtureRequest) -> dict:
    """Run the bundle once and share the result.

    Module-scoped because the run costs minutes of real OCR, and every assertion below
    interrogates the same terminal state — which is the point of an integration gate. Six
    separate runs would also stop being a *bundle* test.
    """
    root = Path(request.getfixturevalue("tmp_path_factory").mktemp("gate"))
    data_dir = root / "data"

    # The deployed pipeline, not a hand-assembled one: the same `create_app` the CLI's
    # `serve` runs, and the same `build_worker` beside it, over one storage root — and the
    # same real Tesseract `serve` attaches. Wiring the gate differently from the deployment
    # would leave the deployment's wiring untested, which is the one thing a gate is for.
    client = TestClient(create_app(data_dir))
    storage = Storage(data_dir).ensure()

    # The one deliberate difference from `serve`, and it is the safe direction: a cassette
    # in place of the live vision client. F07's fixture assertion is that its pages
    # *escalate*, so a gate with no vision client at all would stop at the escalation
    # boundary and never exercise §6 — but a gate that opened a socket would make CI depend
    # on an API key and would send fixture images to a third party. The cassette is the
    # mechanism the build plan chose for exactly this.
    #
    # The recorded text is a stub, not a measurement. Nothing here scores it; the assertions
    # below are about states, reasons and contract conformance.
    worker = build_worker(data_dir, TesseractEngine(), gate_cassette(root / "cassettes"))

    response = client.post(
        "/jobs",
        files=[
            ("files", (name, payload(), "application/octet-stream")) for name, payload in BUNDLE
        ],
    )
    assert response.status_code == 201, response.text
    job_id = response.json()["job_id"]

    worker.drain()

    manifest = client.get(f"/jobs/{job_id}").json()
    return {"client": client, "job_id": job_id, "manifest": manifest, "storage": storage}


def records(gate: dict) -> dict[str, dict]:
    return {record["original_filename"]: record for record in gate["manifest"]["files"]}


# --- the terminal manifest ------------------------------------------------------------


def test_the_job_reaches_a_terminal_state(gate: dict) -> None:
    """Two files are rejected outright, so the bundle cannot be a clean COMPLETED — and it
    must not hang or fail wholesale either."""
    assert gate["manifest"]["state"] == JobState.COMPLETED_WITH_ERRORS.value


def test_every_file_reached_a_terminal_state(gate: dict) -> None:
    """No file left RUNNING or QUEUED. A bundle that reports terminal while a file is still
    in flight is the failure mode the orchestrator's sole-writer discipline exists to
    prevent."""
    terminal = {FileState.SUCCEEDED.value, FileState.FAILED.value, FileState.REJECTED.value}
    for name, record in records(gate).items():
        assert record["state"] in terminal, f"{name} is {record['state']}"


def test_a_rejected_file_never_fails_the_bundle(gate: dict) -> None:
    """ARCHITECTURE.md §6 and the F13/F15 fixture assertions: "sibling files in bundle
    SUCCEEDED". This is the single most important claim in the gate."""
    by_name = records(gate)
    for name in CONVERTED:
        assert by_name[name]["state"] == FileState.SUCCEEDED.value, (
            f"{name} did not survive a bundle containing rejected files"
        )


@pytest.mark.parametrize(("name", "reason"), sorted(REJECTED.items()))
def test_a_rejected_file_carries_its_specific_reason(
    gate: dict, name: str, reason: ReasonCode
) -> None:
    """A reason code is the whole user-facing explanation, so a generic one is a bug even
    when the state is right."""
    record = records(gate)[name]
    assert record["state"] == FileState.REJECTED.value
    assert record["reason"] == reason.value


def test_the_drm_file_was_never_read(gate: dict) -> None:
    """WP09 checks `META-INF/encryption.xml` before any content read, and nothing about a
    DRM file may reach the output tree. Circumventing DRM is not something this system
    does, so the absence of output is a correctness property, not an accident."""
    record = records(gate)["F13.epub"]
    assert not list(gate["storage"].out_dir(record["file_sha256"]).glob("*"))


# --- the outputs ----------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(CONVERTED))
def test_each_converted_file_has_downloadable_contract_conformant_output(
    gate: dict, name: str
) -> None:
    """The interoperation check, over HTTP rather than over a function call: what the user
    downloads is what the contract validator passes."""
    record = records(gate)[name]
    response = gate["client"].get(
        f"/jobs/{gate['job_id']}/files/{record['file_sha256']}/output"
    )
    assert response.status_code == 200

    markdown = response.content.decode("utf-8")
    assert check_document(markdown) == [], f"{name} violates the output contract"
    assert markdown.startswith("---\n"), f"{name} has no front matter"


def test_the_document_is_named_for_the_uploaded_file_not_its_hash(gate: dict) -> None:
    """A regression the service path had and the CLI never did: the worker converts from a
    content-addressed blob whose filename *is* the hash, so `source` came out as 64 hex
    characters. Every 404 test passed while this was broken."""
    record = records(gate)["F01.pdf"]
    response = gate["client"].get(
        f"/jobs/{gate['job_id']}/files/{record['file_sha256']}/output"
    )
    assert 'source: "F01.pdf"' in response.content.decode("utf-8")


def test_the_mixed_file_used_more_than_one_route(gate: dict) -> None:
    """F09's whole assertion: "one file, three routes". A document-level routing decision
    would pass every single-route fixture and fail here."""
    sidecar = read_sidecar(gate, "F09.pdf")
    assert sidecar is not None, "F09 has pages that are not ok, so it must have a sidecar"
    routes = {page["route"] for page in sidecar["pages"]}
    assert len(routes) > 1, f"F09 used only {routes}"


# --- the sidecars ---------------------------------------------------------------------


def read_sidecar(gate: dict, name: str) -> dict | None:
    record = records(gate)[name]
    found = list(gate["storage"].out_dir(record["file_sha256"]).glob("*.metadata.json"))
    return json.loads(found[0].read_text(encoding="utf-8")) if found else None


def test_a_file_with_imperfect_pages_carries_a_sidecar(gate: dict) -> None:
    """PIPELINE.md §10's write condition. F07 is degraded past legibility, so it cannot
    convert cleanly and its sidecar is not optional — the sidecar's *absence* is the signal
    that a conversion was clean, so a missing one here would assert the opposite of the
    truth."""
    assert read_sidecar(gate, "F07.pdf") is not None


def test_a_clean_conversion_needs_no_sidecar(gate: dict) -> None:
    """The other half of the same condition, and the reason it is a condition rather than
    an always-write: F01 is born-digital and converts perfectly."""
    assert read_sidecar(gate, "F01.pdf") is None


def test_no_page_is_silently_downgraded(gate: dict) -> None:
    """Decision D3: never silent. Every page that is not `ok` must say what it is, and every
    failure must carry a reason — a page cannot be `failed` with nothing to explain it."""
    for name in CONVERTED:
        sidecar = read_sidecar(gate, name)
        if sidecar is None:
            continue
        for page in sidecar["pages"]:
            assert page["status"] in {status.value for status in PageStatus}
            if page["status"] == PageStatus.FAILED.value:
                assert page.get("failure_reason"), f"{name} page {page['page']} failed mutely"


def test_every_sidecar_records_the_tools_that_produced_it(gate: dict) -> None:
    """METADATA_SCHEMA.md §3, and §4's recalibration trigger: output that does not say which
    engine produced it cannot be replayed or recalibrated against."""
    for name in CONVERTED:
        sidecar = read_sidecar(gate, name)
        if sidecar is None:
            continue
        versions = sidecar.get("tool_versions") or {}
        assert versions.get("application"), f"{name} does not name the application"


def test_the_degraded_file_never_reports_a_page_as_sound(gate: dict) -> None:
    """F07's fixture assertion, at the level the gate cares about: a page OCR could barely
    read must not arrive at `ok`. This is D3's whole purpose, checked end to end rather than
    at the unit that decides it."""
    sidecar = read_sidecar(gate, "F07.pdf")
    assert sidecar is not None
    assert all(page["status"] != PageStatus.OK.value for page in sidecar["pages"]), (
        "a page of an illegible scan was reported as sound"
    )
