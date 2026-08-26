"""WP12 acceptance: the web UI.

Its three criteria: the four flags round-trip into the JobManifest, a
COMPLETED_WITH_ERRORS job renders per-file reasons, and downloads deliver the emitted
artefacts byte-identical.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pdfepub2md.api import create_app
from pdfepub2md.schemas import JobState, ReasonCode
from pdfepub2md.store import Storage
from pdfepub2md.ui.routes import REASON_HELP
from pdfepub2md.worker import FileWorker, build_worker
from tests.fixtures.gen.epubs import f13_drm_epub
from tests.fixtures.gen.pdfs import f01_born_digital


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(tmp_path / "data"), follow_redirects=False)


@pytest.fixture
def worker(tmp_path: Path) -> FileWorker:
    return build_worker(tmp_path / "data")


def upload(name: str, data: bytes) -> tuple[str, tuple[str, io.BytesIO, str]]:
    return ("files", (name, io.BytesIO(data), "application/octet-stream"))


def submit(client: TestClient, *uploads, **form: str) -> str:
    """Post the form and return the job id from the redirect."""
    response = client.post("/ui/jobs", files=list(uploads), data=form)
    assert response.status_code == 303, response.text
    return response.headers["location"].rsplit("/", 1)[-1]


# --- the pages render -------------------------------------------------------------


def test_the_upload_page_renders(client: TestClient) -> None:
    response = client.get("/ui")
    assert response.status_code == 200
    assert "Convert" in response.text


def test_the_upload_page_explains_each_flag(client: TestClient) -> None:
    """A user choosing ``allow_vision`` is choosing whether their content leaves the host
    (ARCHITECTURE.md §8). A bare checkbox label would not say so."""
    text = client.get("/ui").text
    assert "sends data off this host" in text
    assert "vision_disabled" in text


def test_a_job_page_renders(client: TestClient) -> None:
    job_id = submit(client, upload("a.pdf", f01_born_digital().data))
    response = client.get(f"/ui/jobs/{job_id}")
    assert response.status_code == 200
    assert "a.pdf" in response.text


def test_an_unknown_job_is_a_404(client: TestClient) -> None:
    assert client.get("/ui/jobs/6f1d2c34-9a8b-4c5d-8e7f-102938475665").status_code == 404


# --- flags round-trip -------------------------------------------------------------


def test_the_four_flags_round_trip_into_the_manifest(client: TestClient) -> None:
    """WP12's first criterion. Building JobFlags in the handler — rather than a UI-shaped
    dict — is what makes this true by construction."""
    job_id = submit(
        client,
        upload("a.pdf", f01_born_digital().data),
        allow_vision="true",
        strict="true",
        double_pass="true",
        sidecar_always="true",
    )
    flags = client.get(f"/jobs/{job_id}").json()["flags"]
    assert flags == {
        "allow_vision": True, "strict": True, "double_pass": True, "sidecar": "always"
    }


def test_unchecked_boxes_become_false(client: TestClient) -> None:
    """An HTML checkbox sends nothing when unchecked, so absence is the signal. Reading it
    as "unset, use the default" would silently re-enable egress a user had turned off."""
    job_id = submit(client, upload("a.pdf", f01_born_digital().data))
    flags = client.get(f"/jobs/{job_id}").json()["flags"]
    assert flags == {
        "allow_vision": False, "strict": False, "double_pass": False, "sidecar": "auto"
    }


# --- per-file reasons -------------------------------------------------------------


def test_a_partly_failed_job_renders_every_reason(
    client: TestClient, worker: FileWorker
) -> None:
    """WP12's second criterion: "a COMPLETED_WITH_ERRORS job renders per-file reasons"."""
    job_id = submit(
        client,
        upload("F01.pdf", f01_born_digital().data),
        upload("F13.epub", f13_drm_epub().data),
        upload("F15.pdf", b"truncated nonsense"),
    )
    worker.drain()

    page = client.get(f"/ui/jobs/{job_id}").text
    assert JobState.COMPLETED_WITH_ERRORS.value in page
    assert ReasonCode.DRM_PROTECTED.value in page
    assert ReasonCode.TYPE_SNIFF_FAILED.value in page


def test_a_reason_is_shown_with_its_explanation(
    client: TestClient, worker: FileWorker
) -> None:
    """The code is what an operator greps for; the sentence is what makes the page usable
    by someone who has not read PIPELINE.md."""
    job_id = submit(client, upload("F13.epub", f13_drm_epub().data))
    worker.drain()

    page = client.get(f"/ui/jobs/{job_id}").text
    assert REASON_HELP["drm_protected"] in page


def test_every_reason_code_has_an_explanation() -> None:
    """A code with no gloss would render as a bare identifier with nothing beside it."""
    assert {code.value for code in ReasonCode} == set(REASON_HELP)


# --- downloads --------------------------------------------------------------------


def test_a_successful_file_offers_a_download(
    client: TestClient, worker: FileWorker
) -> None:
    job_id = submit(client, upload("F01.pdf", f01_born_digital().data))
    worker.drain()

    page = client.get(f"/ui/jobs/{job_id}").text
    assert "/output" in page
    assert "Markdown" in page


def test_the_download_is_byte_identical(
    tmp_path: Path, client: TestClient, worker: FileWorker
) -> None:
    """WP12's third criterion. The UI links to the API's file route rather than
    re-reading or re-rendering anything, which is what keeps this true."""
    job_id = submit(client, upload("F01.pdf", f01_born_digital().data))
    worker.drain()

    manifest = client.get(f"/jobs/{job_id}").json()
    sha = manifest["files"][0]["file_sha256"]
    served = client.get(f"/jobs/{job_id}/files/{sha}/output").content

    on_disk = next(Storage(tmp_path / "data").out_dir(sha).glob("*.md")).read_bytes()
    assert served == on_disk


def test_a_refused_file_offers_no_download(
    client: TestClient, worker: FileWorker
) -> None:
    job_id = submit(client, upload("F13.epub", f13_drm_epub().data))
    worker.drain()

    page = client.get(f"/ui/jobs/{job_id}").text
    assert "/output" not in page


# --- live jobs --------------------------------------------------------------------


def test_a_live_job_refreshes_itself(client: TestClient) -> None:
    """No JavaScript: a page that reloads until the job is terminal needs none, and the
    smaller surface is worth more here than partial updates."""
    job_id = submit(client, upload("a.pdf", f01_born_digital().data))
    assert "http-equiv=\"refresh\"" in client.get(f"/ui/jobs/{job_id}").text


def test_a_finished_job_stops_refreshing(client: TestClient, worker: FileWorker) -> None:
    job_id = submit(client, upload("a.pdf", f01_born_digital().data))
    worker.drain()
    assert "http-equiv=\"refresh\"" not in client.get(f"/ui/jobs/{job_id}").text


def test_finished_jobs_are_listed_on_the_index(client: TestClient, worker: FileWorker) -> None:
    job_id = submit(client, upload("a.pdf", f01_born_digital().data))
    worker.drain()
    assert job_id[:8] in client.get("/ui").text


def test_the_events_are_shown(client: TestClient, worker: FileWorker) -> None:
    """The manifest says what is true now; the log says how it got there."""
    job_id = submit(client, upload("a.pdf", f01_born_digital().data))
    worker.drain()

    page = client.get(f"/ui/jobs/{job_id}").text
    assert "job_created" in page
    assert "file_state" in page
