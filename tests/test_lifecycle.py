"""WP02 completion: retention and deletion (ARCHITECTURE.md §7).

WP02's acceptance names the accelerated-clock test: "lifecycle deletion removes /work and
/blobs entries on the specified schedule ... and never touches /out". The clock is injected
rather than waited on, so a 30-day rule is testable in milliseconds.
"""

from __future__ import annotations

import hashlib
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from pdfepub2md.orchestrator import JobStore, Orchestrator
from pdfepub2md.queue import SqliteQueue
from pdfepub2md.schemas import (
    FileRecord,
    FileState,
    JobFlags,
    JobManifest,
    JobState,
    SourceFormat,
)
from pdfepub2md.store import StageKey, Storage, Workspace, write_blob
from pdfepub2md.store.lifecycle import BLOB_RETENTION_DAYS, WORK_GRACE_HOURS, Lifecycle


@pytest.fixture
def world(tmp_path: Path) -> tuple[Storage, JobStore, Orchestrator, Lifecycle]:
    storage = Storage(tmp_path / "data").ensure()
    store = JobStore(storage)
    orchestrator = Orchestrator(store, SqliteQueue(tmp_path / "queue.db"))
    return storage, store, orchestrator, Lifecycle(storage, store)


def digest(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()


def seed_file(storage: Storage, seed: str) -> str:
    """A blob, a rendered page and a stage output, as a real conversion would leave."""
    info = write_blob(storage, io.BytesIO(seed.encode() * 100))
    workspace = Workspace(storage)
    workspace.store_render(info.sha256, 1, b"\x89PNG\r\n\x1a\npretend")
    workspace.store(StageKey(info.sha256, 1, "ocr", "v1"), {"page_conf": 40.0})
    return info.sha256


def finished_job(orchestrator: Orchestrator, *shas: str) -> JobManifest:
    manifest = JobManifest(
        job_id=uuid4(),
        created_at=datetime.now(UTC),
        state=JobState.CREATED,
        flags=JobFlags(),
        files=[
            FileRecord(
                file_sha256=sha,
                original_filename="a.pdf",
                size_bytes=100,
                format=SourceFormat.PDF,
                state=FileState.QUEUED,
            )
            for sha in shas
        ],
    )
    orchestrator.create_job(manifest)
    for sha in shas:
        orchestrator.report(manifest.job_id, sha, FileState.PROCESSING)
        orchestrator.report(manifest.job_id, sha, FileState.SUCCEEDED)
    return orchestrator.status(manifest.job_id)


# --- /work ------------------------------------------------------------------------


def test_work_survives_inside_the_grace_window(world) -> None:
    """§7 keeps the render for 72 hours "for inspection" — a failure is investigated after
    the job ends, not during it."""
    storage, _, orchestrator, lifecycle = world
    sha = seed_file(storage, "a")
    finished_job(orchestrator, sha)

    lifecycle.sweep(now=datetime.now(UTC) + timedelta(hours=WORK_GRACE_HOURS - 1))
    assert storage.file_work(sha).exists()


def test_work_is_removed_after_the_grace_window(world) -> None:
    """§7: "Deletion is a hard requirement for page images because they may contain the
    most sensitive renderings of user content"."""
    storage, _, orchestrator, lifecycle = world
    sha = seed_file(storage, "a")
    finished_job(orchestrator, sha)
    assert storage.render(sha, 1).exists()

    sweep = lifecycle.sweep(now=datetime.now(UTC) + timedelta(hours=WORK_GRACE_HOURS + 1))

    assert sweep.work_removed == (sha,)
    assert not storage.file_work(sha).exists()
    assert not storage.render(sha, 1).exists()


def test_work_for_a_live_job_is_never_removed(world) -> None:
    """No terminal time means the job is still running, and its renders are still needed."""
    storage, _, orchestrator, lifecycle = world
    sha = seed_file(storage, "a")

    manifest = JobManifest(
        job_id=uuid4(), created_at=datetime.now(UTC), state=JobState.CREATED,
        flags=JobFlags(),
        files=[FileRecord(
            file_sha256=sha, original_filename="a.pdf", size_bytes=100,
            format=SourceFormat.PDF, state=FileState.QUEUED,
        )],
    )
    orchestrator.create_job(manifest)

    sweep = lifecycle.sweep(now=datetime.now(UTC) + timedelta(days=365))
    assert sweep.work_removed == ()
    assert storage.file_work(sha).exists()


# --- /blobs -----------------------------------------------------------------------


def test_a_blob_survives_inside_its_retention(world) -> None:
    storage, _, orchestrator, lifecycle = world
    sha = seed_file(storage, "a")
    finished_job(orchestrator, sha)

    lifecycle.sweep(now=datetime.now(UTC) + timedelta(days=BLOB_RETENTION_DAYS - 1))
    assert storage.blob(sha).exists()


def test_a_blob_is_removed_after_its_retention(world) -> None:
    storage, _, orchestrator, lifecycle = world
    sha = seed_file(storage, "a")
    finished_job(orchestrator, sha)

    sweep = lifecycle.sweep(now=datetime.now(UTC) + timedelta(days=BLOB_RETENTION_DAYS + 1))
    assert sweep.blobs_removed == (sha,)
    assert not storage.blob(sha).exists()


def test_a_shared_blob_waits_for_the_last_job(world) -> None:
    """§7 says the *last* referencing job, and content addressing makes sharing normal:
    deleting on the first job's expiry would pull the source out from under the others.
    """
    storage, _, orchestrator, lifecycle = world
    sha = seed_file(storage, "a")

    old = finished_job(orchestrator, sha)
    del old
    later = datetime.now(UTC) + timedelta(days=BLOB_RETENTION_DAYS - 1)

    # A second job referencing the same content, finishing much later.
    recent = JobManifest(
        job_id=uuid4(), created_at=later, state=JobState.CREATED, flags=JobFlags(),
        files=[FileRecord(
            file_sha256=sha, original_filename="a.pdf", size_bytes=100,
            format=SourceFormat.PDF, state=FileState.QUEUED,
        )],
    )
    orchestrator.create_job(recent)

    sweep = lifecycle.sweep(now=datetime.now(UTC) + timedelta(days=BLOB_RETENTION_DAYS + 1))
    assert sweep.blobs_removed == (), "a live job's source was deleted underneath it"
    assert storage.blob(sha).exists()


# --- /out -------------------------------------------------------------------------


def test_out_is_never_touched(world) -> None:
    """§7: "/out persists until user deletion." No elapsed time makes the sweep remove it."""
    storage, _, orchestrator, lifecycle = world
    sha = seed_file(storage, "a")
    finished_job(orchestrator, sha)

    directory = storage.out_dir(sha)
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / "a.md"
    output.write_text("# Kept\n", encoding="utf-8")

    lifecycle.sweep(now=datetime.now(UTC) + timedelta(days=365 * 10))
    assert output.exists()
    assert output.read_text(encoding="utf-8") == "# Kept\n"


# --- properties --------------------------------------------------------------------


def test_a_sweep_is_idempotent(world) -> None:
    """It runs on a timer, so a second pass must find nothing rather than error."""
    storage, _, orchestrator, lifecycle = world
    sha = seed_file(storage, "a")
    finished_job(orchestrator, sha)
    future = datetime.now(UTC) + timedelta(days=BLOB_RETENTION_DAYS + 1)

    first = lifecycle.sweep(now=future)
    second = lifecycle.sweep(now=future)

    assert first.total > 0
    assert second.total == 0


def test_unreferenced_work_is_left_alone(world) -> None:
    """No job references it. Deleting on an absence is how a bug becomes data loss, so an
    unknown is a reason to keep rather than a reason to remove."""
    storage, _, _, lifecycle = world
    orphan = digest("orphan")
    Workspace(storage).store_render(orphan, 1, b"\x89PNG")

    sweep = lifecycle.sweep(now=datetime.now(UTC) + timedelta(days=365))
    assert sweep.work_removed == ()
    assert storage.file_work(orphan).exists()


def test_the_windows_match_the_specification() -> None:
    assert WORK_GRACE_HOURS == 72
    assert BLOB_RETENTION_DAYS == 30
