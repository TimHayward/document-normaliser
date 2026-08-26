"""WP04 acceptance: the state machines, idempotency and worker recovery.

TEST_STRATEGY.md §2's four bundle-and-state tests, plus the transition rules of
ARCHITECTURE.md §6 that make them enforceable.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from pdfepub2md.orchestrator import (
    MAX_ATTEMPTS,
    IllegalTransition,
    JobStore,
    Orchestrator,
    aggregate,
    check_file_transition,
    check_job_transition,
)
from pdfepub2md.queue import SqliteQueue
from pdfepub2md.schemas import (
    FileRecord,
    FileState,
    FileTask,
    JobFlags,
    JobManifest,
    JobState,
    ReasonCode,
    SourceFormat,
)
from pdfepub2md.store import Storage


def sha(seed: str) -> str:
    return (seed * 64)[:64]


def manifest(*files: FileRecord) -> JobManifest:
    return JobManifest(
        job_id=uuid4(),
        created_at=datetime.now(UTC),
        state=JobState.CREATED,
        flags=JobFlags(),
        files=list(files),
    )


def record(seed: str, state: FileState = FileState.QUEUED, **kwargs: object) -> FileRecord:
    return FileRecord(
        file_sha256=sha(seed),
        original_filename=f"{seed}.pdf",
        size_bytes=1024,
        format=SourceFormat.PDF,
        state=state,
        **kwargs,  # type: ignore[arg-type]
    )


@pytest.fixture
def orchestrator(tmp_path: Path) -> Orchestrator:
    storage = Storage(tmp_path / "data").ensure()
    return Orchestrator(JobStore(storage), SqliteQueue(tmp_path / "queue.db"))


# --- transition rules -----------------------------------------------------------------


def test_a_file_cannot_skip_processing() -> None:
    with pytest.raises(IllegalTransition):
        check_file_transition(FileState.QUEUED, FileState.SUCCEEDED)


def test_rejection_is_reachable_only_before_processing() -> None:
    """§6 reaches REJECTED from QUEUED only: rejection is a *pre-processing* refusal —
    limits, type sniff, DRM, a missing password. A file that broke midway is FAILED."""
    check_file_transition(FileState.QUEUED, FileState.REJECTED)
    with pytest.raises(IllegalTransition):
        check_file_transition(FileState.PROCESSING, FileState.REJECTED)


def test_terminal_file_states_are_final() -> None:
    for state in (FileState.SUCCEEDED, FileState.FAILED, FileState.REJECTED):
        with pytest.raises(IllegalTransition):
            check_file_transition(state, FileState.PROCESSING)


def test_a_job_cannot_be_cancelled_once_terminal() -> None:
    check_job_transition(JobState.RUNNING, JobState.CANCELLED)
    with pytest.raises(IllegalTransition):
        check_job_transition(JobState.COMPLETED, JobState.CANCELLED)


# --- aggregation ----------------------------------------------------------------------


def test_all_succeeded_completes() -> None:
    assert aggregate([FileState.SUCCEEDED, FileState.SUCCEEDED]) is JobState.COMPLETED


def test_none_succeeded_fails() -> None:
    """§6: FAILED is "0 files SUCCEEDED". Reporting partial success for a job that produced
    nothing would be a lie the UI would faithfully repeat."""
    assert aggregate([FileState.REJECTED, FileState.FAILED]) is JobState.FAILED


def test_a_mixed_bundle_completes_with_errors() -> None:
    states = [FileState.SUCCEEDED, FileState.REJECTED]
    assert aggregate(states) is JobState.COMPLETED_WITH_ERRORS


def test_a_job_with_work_in_flight_has_no_terminal_state_yet() -> None:
    assert aggregate([FileState.SUCCEEDED, FileState.PROCESSING]) is None


# --- TEST_STRATEGY.md §2, test 1 -------------------------------------------------------


def test_a_bundle_with_one_good_file_and_two_bad_completes_with_errors(
    orchestrator: Orchestrator,
) -> None:
    """§2: "Upload of {F01, F13, F15} as one bundle: job terminal state
    COMPLETED_WITH_ERRORS; F01 SUCCEEDED with output present; the other two carry their
    reasons"."""
    job = manifest(
        record("a"),
        record("b", FileState.REJECTED, reason=ReasonCode.DRM_PROTECTED),
        record("c", FileState.REJECTED, reason=ReasonCode.TYPE_SNIFF_FAILED),
    )
    orchestrator.create_job(job)

    orchestrator.report(job.job_id, sha("a"), FileState.PROCESSING)
    result = orchestrator.report(job.job_id, sha("a"), FileState.SUCCEEDED)

    assert result.state is JobState.COMPLETED_WITH_ERRORS
    by_sha = {r.file_sha256: r for r in result.files}
    assert by_sha[sha("a")].state is FileState.SUCCEEDED
    assert by_sha[sha("b")].reason is ReasonCode.DRM_PROTECTED
    assert by_sha[sha("c")].reason is ReasonCode.TYPE_SNIFF_FAILED


def test_a_rejected_file_is_never_dispatched(orchestrator: Orchestrator) -> None:
    """There is nothing for a worker to do with a file refused at intake, and enqueuing it
    would make the queue depth lie about how much work remains."""
    job = manifest(record("a"), record("b", FileState.REJECTED, reason=ReasonCode.DRM_PROTECTED))
    orchestrator.create_job(job)
    assert orchestrator.queue.depth() == 1


def test_a_bundle_where_everything_was_refused_fails(orchestrator: Orchestrator) -> None:
    job = manifest(
        record("b", FileState.REJECTED, reason=ReasonCode.DRM_PROTECTED),
        record("c", FileState.REJECTED, reason=ReasonCode.LIMIT_EXCEEDED),
    )
    result = orchestrator.create_job(job)
    assert result.state is JobState.FAILED
    assert orchestrator.queue.depth() == 0


def test_file_isolation_is_absolute(orchestrator: Orchestrator) -> None:
    """§6: "No exception, timeout or refusal in one file's worker may alter another file's
    state." One file failing must leave its siblings exactly as they were."""
    job = manifest(record("a"), record("b"), record("c"))
    orchestrator.create_job(job)

    orchestrator.report(job.job_id, sha("a"), FileState.PROCESSING)
    result = orchestrator.report(
        job.job_id, sha("a"), FileState.FAILED, ReasonCode.PDF_PARSE_ERROR
    )

    others = {r.file_sha256: r.state for r in result.files if r.file_sha256 != sha("a")}
    assert set(others.values()) == {FileState.QUEUED}
    assert result.state is JobState.RUNNING, "the job settled before its files finished"


# --- TEST_STRATEGY.md §2, test 2: idempotency ------------------------------------------


def test_a_duplicate_delivery_changes_nothing(orchestrator: Orchestrator, tmp_path: Path) -> None:
    """§2's idempotency contract test: re-enqueue a completed FileTask; states unchanged.

    At-least-once delivery makes duplicates normal rather than exceptional, so the second
    delivery must be inert.
    """
    job = manifest(record("a"))
    orchestrator.create_job(job)
    orchestrator.report(job.job_id, sha("a"), FileState.PROCESSING)
    before = orchestrator.report(job.job_id, sha("a"), FileState.SUCCEEDED)

    orchestrator.queue.enqueue(FileTask(job_id=job.job_id, file_sha256=sha("a"), attempt=1))
    lease = orchestrator.queue.claim()
    assert lease is not None

    after = orchestrator.status(job.job_id)
    assert after.state is before.state
    assert [r.state for r in after.files] == [r.state for r in before.files]


def test_a_terminal_file_refuses_further_transitions(orchestrator: Orchestrator) -> None:
    """The mechanism behind idempotency: a redelivered task cannot re-open a finished file."""
    job = manifest(record("a"))
    orchestrator.create_job(job)
    orchestrator.report(job.job_id, sha("a"), FileState.PROCESSING)
    orchestrator.report(job.job_id, sha("a"), FileState.SUCCEEDED)

    with pytest.raises(IllegalTransition):
        orchestrator.report(job.job_id, sha("a"), FileState.PROCESSING)


# --- TEST_STRATEGY.md §2, test 3: worker loss ------------------------------------------


def test_a_lost_worker_returns_the_file_once(orchestrator: Orchestrator) -> None:
    """§9: "A worker heartbeat lapse of 10 minutes returns the file to QUEUED at most
    once"."""
    job = manifest(record("a"))
    orchestrator.create_job(job)
    lease = orchestrator.queue.claim()
    assert lease is not None
    orchestrator.report(job.job_id, sha("a"), FileState.PROCESSING)

    later = datetime.now(UTC) + timedelta(minutes=11)
    recovery = orchestrator.recover_lost_workers(now=later)

    assert recovery.requeued == (sha("a"),)
    assert recovery.lost == ()
    assert orchestrator.status(job.job_id).files[0].state is FileState.QUEUED


def test_a_second_lapse_marks_the_file_lost(orchestrator: Orchestrator) -> None:
    """§9: "a second lapse marks it FAILED ``worker_lost``".

    The bound is what stops a file that reliably kills its worker from being redelivered
    forever while the job never reaches a terminal state.
    """
    job = manifest(record("a"))
    orchestrator.create_job(job)

    orchestrator.queue.claim()
    orchestrator.report(job.job_id, sha("a"), FileState.PROCESSING)
    first = datetime.now(UTC) + timedelta(minutes=11)
    orchestrator.recover_lost_workers(now=first)

    orchestrator.queue.claim(now=first)
    orchestrator.report(job.job_id, sha("a"), FileState.PROCESSING)
    second = first + timedelta(minutes=11)
    recovery = orchestrator.recover_lost_workers(now=second)

    assert recovery.lost == (sha("a"),)
    result = orchestrator.status(job.job_id)
    assert result.files[0].state is FileState.FAILED
    assert result.files[0].reason is ReasonCode.WORKER_LOST
    assert result.state is JobState.FAILED


def test_recovery_ignores_a_file_that_finished_in_the_meantime(
    orchestrator: Orchestrator,
) -> None:
    """A lease can lapse between the worker finishing and the sweep running. Reviving a
    completed file would undo real work."""
    job = manifest(record("a"))
    orchestrator.create_job(job)
    orchestrator.queue.claim()
    orchestrator.report(job.job_id, sha("a"), FileState.PROCESSING)
    orchestrator.report(job.job_id, sha("a"), FileState.SUCCEEDED)

    recovery = orchestrator.recover_lost_workers(now=datetime.now(UTC) + timedelta(minutes=11))
    assert recovery == recovery.__class__()
    assert orchestrator.status(job.job_id).files[0].state is FileState.SUCCEEDED


def test_the_attempt_bound_matches_the_schema() -> None:
    """INTERFACES.md §8 bounds ``FileTask.attempt`` to 2, which is §9's "at most once"
    recovery seen from the other side."""
    assert MAX_ATTEMPTS == 2
    with pytest.raises(Exception, match="less than or equal to 2"):
        FileTask(job_id=uuid4(), file_sha256=sha("a"), attempt=3)


# --- the event log ---------------------------------------------------------------------


def test_every_transition_is_recorded(orchestrator: Orchestrator) -> None:
    """§7 makes the log append-only because the manifest answers "what is true now" and
    loses its history on every write. When a file ends up ``worker_lost``, the question is
    usually how it got there."""
    job = manifest(record("a"))
    orchestrator.create_job(job)
    orchestrator.report(job.job_id, sha("a"), FileState.PROCESSING)
    orchestrator.report(job.job_id, sha("a"), FileState.SUCCEEDED)

    kinds = [event["kind"] for event in orchestrator.store.events(job.job_id)]
    assert kinds.count("file_state") == 2
    assert "job_created" in kinds

    states = [e["state"] for e in orchestrator.store.events(job.job_id) if e["kind"] == "job_state"]
    assert states == ["VALIDATING", "RUNNING", "COMPLETED"]


def test_the_terminal_time_is_recoverable_from_the_log(orchestrator: Orchestrator) -> None:
    """The lifecycle rules of §7 are "terminal state plus a grace window", so the *time* of
    that transition is what they need — and only the append-only log keeps it."""
    job = manifest(record("a"))
    orchestrator.create_job(job)
    assert orchestrator.store.terminal_at(job.job_id) is None

    orchestrator.report(job.job_id, sha("a"), FileState.PROCESSING)
    orchestrator.report(job.job_id, sha("a"), FileState.SUCCEEDED)
    assert orchestrator.store.terminal_at(job.job_id) is not None
