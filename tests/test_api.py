"""WP03 acceptance: intake, refusals, and the bundle test of TEST_STRATEGY.md §2.

Driven through the real HTTP app rather than by calling intake directly, because §2's
assertion is about "the exact JobManifest terminal content" a client sees.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pdfepub2md.api import create_app
from pdfepub2md.api.intake import MAX_FILES_PER_BUNDLE, Intake, Upload, sniff
from pdfepub2md.schemas import FileState, JobState, ReasonCode, SourceFormat
from pdfepub2md.store import Storage
from pdfepub2md.worker import FileWorker
from tests.fixtures.gen.epubs import f11_standard_epub3, f13_drm_epub
from tests.fixtures.gen.pdfs import f01_born_digital


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(tmp_path / "data"))


@pytest.fixture
def worker(tmp_path: Path) -> FileWorker:
    from pdfepub2md.worker import build_worker

    return build_worker(tmp_path / "data")


def upload(name: str, data: bytes) -> tuple[str, tuple[str, io.BytesIO, str]]:
    return ("files", (name, io.BytesIO(data), "application/octet-stream"))


# --- sniffing -------------------------------------------------------------------------


def test_a_pdf_is_recognised_by_magic_bytes(tmp_path: Path) -> None:
    path = tmp_path / "a.pdf"
    path.write_bytes(f01_born_digital().data)
    assert sniff(path) == (SourceFormat.PDF, None)


def test_an_epub_is_recognised_by_its_mimetype_member(tmp_path: Path) -> None:
    path = tmp_path / "a.epub"
    path.write_bytes(f11_standard_epub3().data)
    assert sniff(path) == (SourceFormat.EPUB, None)


def test_the_extension_is_never_consulted(tmp_path: Path) -> None:
    """§1 sniffs magic bytes because the filename is user-supplied. F15 is a truncated file
    with a .pdf extension, and trusting the name would send it into the parser to fail
    there rather than being refused cleanly at the door."""
    path = tmp_path / "actually-an-epub.pdf"
    path.write_bytes(f11_standard_epub3().data)
    assert sniff(path)[0] is SourceFormat.EPUB


def test_a_truncated_file_fails_the_sniff(tmp_path: Path) -> None:
    """F15."""
    path = tmp_path / "corrupt.pdf"
    path.write_bytes(b"not a pdf at all")
    assert sniff(path) == (SourceFormat.UNKNOWN, ReasonCode.TYPE_SNIFF_FAILED)


def test_a_drm_epub_sniffs_as_epub_with_its_own_reason(tmp_path: Path) -> None:
    """F13 requires the specific reason. "We could not tell what this is" would be both
    wrong and unhelpful."""
    path = tmp_path / "drm.epub"
    path.write_bytes(f13_drm_epub().data)
    assert sniff(path) == (SourceFormat.EPUB, ReasonCode.DRM_PROTECTED)


def test_an_archive_bomb_is_refused_by_its_declared_size(tmp_path: Path) -> None:
    """ARCHITECTURE.md §8. Declared, not actual: the point is to refuse before expanding."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", zipfile.ZIP_STORED)
        archive.writestr("payload.txt", "x" * 10_000_000)
    path = tmp_path / "bomb.epub"
    path.write_bytes(buffer.getvalue())

    assert sniff(path) == (SourceFormat.EPUB, ReasonCode.ARCHIVE_BOMB)


# --- intake -------------------------------------------------------------------------


def test_an_oversize_file_is_refused_individually(tmp_path: Path) -> None:
    """§6 refuses the file; the bundle proceeds."""
    small = f01_born_digital().data
    intake = Intake(
        storage=Storage(tmp_path / "data").ensure(), max_file_bytes=len(small) + 1024
    )
    manifest = intake.accept(
        [
            Upload("big.pdf", io.BytesIO(b"%PDF-" + b"x" * (len(small) * 2))),
            Upload("small.pdf", io.BytesIO(small)),
        ]
    )

    states = {record.original_filename: record for record in manifest.files}
    assert states["big.pdf"].state is FileState.REJECTED
    assert states["big.pdf"].reason is ReasonCode.LIMIT_EXCEEDED
    assert states["small.pdf"].state is FileState.QUEUED


def test_a_refused_file_still_appears_in_the_manifest(tmp_path: Path) -> None:
    """§6: "A FAILED or REJECTED file still yields a file entry ... listing its reason
    code." Dropping it would leave the user comparing counts to find what vanished."""
    intake = Intake(storage=Storage(tmp_path / "data").ensure())
    manifest = intake.accept([Upload("junk.pdf", io.BytesIO(b"nonsense"))])

    assert len(manifest.files) == 1
    assert manifest.files[0].reason is ReasonCode.TYPE_SNIFF_FAILED


def test_a_refused_file_leaves_no_blob(tmp_path: Path) -> None:
    """It was never accepted, so it should not occupy the content-addressed store."""
    storage = Storage(tmp_path / "data").ensure()
    Intake(storage=storage).accept([Upload("junk.pdf", io.BytesIO(b"nonsense"))])
    assert list(storage.blobs.iterdir()) == []


def test_identical_uploads_share_one_blob(tmp_path: Path) -> None:
    """Content addressing, exercised through intake rather than the store directly."""
    storage = Storage(tmp_path / "data").ensure()
    data = f01_born_digital().data
    manifest = Intake(storage=storage).accept(
        [Upload("a.pdf", io.BytesIO(data)), Upload("b.pdf", io.BytesIO(data))]
    )

    assert manifest.files[0].file_sha256 == manifest.files[1].file_sha256
    assert len(list(storage.blobs.iterdir())) == 1


def test_too_many_files_is_a_bundle_level_refusal(tmp_path: Path) -> None:
    """Distinct from a per-file rejection: this bundle was never a valid request."""
    from pdfepub2md.api.intake import BundleTooLarge

    intake = Intake(storage=Storage(tmp_path / "data").ensure())
    uploads = [Upload(f"{n}.pdf", io.BytesIO(b"%PDF-")) for n in range(MAX_FILES_PER_BUNDLE + 1)]
    with pytest.raises(BundleTooLarge):
        intake.accept(uploads)


# --- the HTTP surface ------------------------------------------------------------------


def test_posting_a_bundle_returns_a_manifest(client: TestClient) -> None:
    response = client.post("/jobs", files=[upload("a.pdf", f01_born_digital().data)])
    assert response.status_code == 201

    body = response.json()
    assert body["state"] == JobState.RUNNING.value
    assert len(body["files"]) == 1


def test_the_four_flags_round_trip_into_the_manifest(client: TestClient) -> None:
    """WP12's acceptance, and the reason the CLI and API share :class:`JobFlags`."""
    response = client.post(
        "/jobs",
        files=[upload("a.pdf", f01_born_digital().data)],
        data={"allow_vision": "false", "strict": "true", "double_pass": "true",
              "sidecar": "always"},
    )
    flags = response.json()["flags"]
    assert flags == {
        "allow_vision": False, "strict": True, "double_pass": True, "sidecar": "always"
    }


def test_status_reflects_the_current_manifest(client: TestClient) -> None:
    created = client.post("/jobs", files=[upload("a.pdf", f01_born_digital().data)]).json()
    fetched = client.get(f"/jobs/{created['job_id']}").json()
    assert fetched == created


def test_an_unknown_job_is_a_404(client: TestClient) -> None:
    assert client.get("/jobs/6f1d2c34-9a8b-4c5d-8e7f-102938475665").status_code == 404


def test_the_event_log_is_exposed(client: TestClient) -> None:
    """The manifest says what is true now; the log says how it got there."""
    created = client.post("/jobs", files=[upload("a.pdf", f01_born_digital().data)]).json()
    events = client.get(f"/jobs/{created['job_id']}/events").json()
    assert [event["kind"] for event in events][:1] == ["job_created"]


def test_a_running_job_can_be_cancelled(client: TestClient) -> None:
    created = client.post("/jobs", files=[upload("a.pdf", f01_born_digital().data)]).json()
    cancelled = client.post(f"/jobs/{created['job_id']}/cancel").json()
    assert cancelled["state"] == JobState.CANCELLED.value


def test_a_terminal_job_cannot_be_cancelled(client: TestClient) -> None:
    """§6 permits cancellation from CREATED, VALIDATING or RUNNING only."""
    created = client.post("/jobs", files=[upload("junk.pdf", b"nonsense")]).json()
    assert created["state"] == JobState.FAILED.value
    assert client.post(f"/jobs/{created['job_id']}/cancel").status_code == 409


def test_a_forbidden_transition_is_refused_not_absorbed(client: TestClient) -> None:
    """§9 puts the orchestrator in front of state precisely so a worker that is wrong about
    it cannot make the manifest wrong too."""
    created = client.post("/jobs", files=[upload("a.pdf", f01_born_digital().data)]).json()
    sha = created["files"][0]["file_sha256"]

    response = client.post(
        f"/internal/files/{sha}/state",
        json={"job_id": created["job_id"], "state": "SUCCEEDED"},
    )
    assert response.status_code == 409


def test_a_worker_report_advances_the_job(client: TestClient) -> None:
    created = client.post("/jobs", files=[upload("a.pdf", f01_born_digital().data)]).json()
    sha = created["files"][0]["file_sha256"]

    client.post(
        f"/internal/files/{sha}/state",
        json={"job_id": created["job_id"], "state": "PROCESSING"},
    )
    final = client.post(
        f"/internal/files/{sha}/state",
        json={"job_id": created["job_id"], "state": "SUCCEEDED"},
    ).json()

    assert final["state"] == JobState.COMPLETED.value


# --- TEST_STRATEGY.md §2, the bundle test ----------------------------------------------


def test_the_f01_f13_f15_bundle_completes_with_errors(
    tmp_path: Path, client: TestClient, worker: FileWorker
) -> None:
    """§2's first test, end to end over HTTP: "job terminal state COMPLETED_WITH_ERRORS;
    F01 SUCCEEDED with output present; the other two carry their reasons"."""
    response = client.post(
        "/jobs",
        files=[
            upload("F01.pdf", f01_born_digital().data),
            upload("F13.epub", f13_drm_epub().data),
            upload("F15.pdf", b"truncated nonsense"),
        ],
    )
    assert response.status_code == 201
    job_id = response.json()["job_id"]

    worker.drain()

    manifest = client.get(f"/jobs/{job_id}").json()
    assert manifest["state"] == JobState.COMPLETED_WITH_ERRORS.value

    by_name = {record["original_filename"]: record for record in manifest["files"]}
    assert by_name["F01.pdf"]["state"] == FileState.SUCCEEDED.value
    assert by_name["F13.epub"]["reason"] == ReasonCode.DRM_PROTECTED.value
    assert by_name["F15.pdf"]["reason"] == ReasonCode.TYPE_SNIFF_FAILED.value


def test_the_successful_file_has_downloadable_output(
    tmp_path: Path, client: TestClient, worker: FileWorker
) -> None:
    """"F01 SUCCEEDED with output present", and WP12's "downloads deliver the emitted
    artefacts byte-identical"."""
    job_id = client.post(
        "/jobs",
        files=[upload("F01.pdf", f01_born_digital().data), upload("F15.pdf", b"nonsense")],
    ).json()["job_id"]
    worker.drain()

    manifest = client.get(f"/jobs/{job_id}").json()
    good = next(r for r in manifest["files"] if r["original_filename"] == "F01.pdf")

    download = client.get(f"/jobs/{job_id}/files/{good['file_sha256']}/output")
    assert download.status_code == 200

    on_disk = next(Storage(tmp_path / "data").out_dir(good["file_sha256"]).glob("*.md"))
    assert download.content == on_disk.read_bytes()


def test_downloading_a_refused_file_explains_why(client: TestClient, worker: FileWorker) -> None:
    job_id = client.post("/jobs", files=[upload("F13.epub", f13_drm_epub().data)]).json()["job_id"]
    worker.drain()

    manifest = client.get(f"/jobs/{job_id}").json()
    sha = manifest["files"][0]["file_sha256"]
    response = client.get(f"/jobs/{job_id}/files/{sha}/output")

    assert response.status_code == 409
    assert "drm_protected" in response.json()["detail"]


def test_the_root_path_redirects_to_the_ui(client: TestClient) -> None:
    """The UI is mounted at /ui, and `/` is the first thing anyone types.

    Left unanswered it returned 404, which is how someone with the app running in front of
    them ends up reading the source to find the URL.
    """
    response = client.get("/", follow_redirects=False)
    assert response.status_code in (307, 302)
    assert response.headers["location"] == "/ui"


def test_following_the_root_redirect_reaches_the_upload_page(client: TestClient) -> None:
    """A redirect to a route that had itself broken would satisfy the test above."""
    response = client.get("/")
    assert response.status_code == 200
    assert "Convert" in response.text


def test_health_reports_queue_depth(client: TestClient) -> None:
    client.post("/jobs", files=[upload("a.pdf", f01_born_digital().data)])
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["queue_depth"] == 1


# --- provenance through the service path ------------------------------------------


def test_the_output_names_the_uploaded_file_not_its_hash(
    tmp_path: Path, client: TestClient, worker: FileWorker
) -> None:
    """OUTPUT_CONTRACT.md §11 defines ``source`` as "original-filename.pdf".

    A regression test with a history: the worker converts from the content-addressed blob,
    whose filename *is* the SHA. Without the original name threaded through, every document
    the service produced named its own hash as its source, and the emitted file was called
    after the hash too — while the CLI path, which converts the user's file directly, looked
    perfectly correct.
    """
    job_id = client.post(
        "/jobs", files=[upload("The Measurement Problem.pdf", f01_born_digital().data)]
    ).json()["job_id"]
    worker.drain()

    manifest = client.get(f"/jobs/{job_id}").json()
    record = manifest["files"][0]
    assert record["output_filename"] == "The Measurement Problem.md"

    served = client.get(
        f"/jobs/{job_id}/files/{record['file_sha256']}/output"
    ).content.decode("utf-8")
    assert 'source: "The Measurement Problem.pdf"' in served
    assert record["file_sha256"] not in served.split("sha256:")[0]


def test_the_sidecar_also_names_the_uploaded_file(
    tmp_path: Path, client: TestClient, worker: FileWorker
) -> None:
    """Provenance is the sidecar's whole job, so naming the hash instead of the file would
    defeat it entirely."""
    import json

    job_id = client.post(
        "/jobs",
        files=[upload("ledgers.pdf", f01_born_digital().data)],
        data={"sidecar": "always"},
    ).json()["job_id"]
    worker.drain()

    manifest = client.get(f"/jobs/{job_id}").json()
    sha = manifest["files"][0]["file_sha256"]
    sidecar = json.loads(
        client.get(f"/jobs/{job_id}/files/{sha}/output?sidecar=true").content
    )
    assert sidecar["source_filename"] == "ledgers.pdf"
    assert sidecar["output_filename"] == "ledgers.md"
