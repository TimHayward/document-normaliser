"""The job orchestrator (ARCHITECTURE.md §6 and §9, WP04).

§9: "The orchestrator is the single writer of job and file states; workers report
transitions through it, never write manifest state directly." Every state change in the
system passes through this class, which is what makes the state machines of
:mod:`pdfepub2md.orchestrator.states` enforceable rather than advisory.

Two rules carry most of the weight.

**File isolation is absolute** (§6). No exception, timeout or refusal in one file's worker
may alter another file's state. Nothing here takes a whole-job action in response to a
single file's outcome except recomputing the aggregate, which is a pure function of every
file's terminal state.

**A lost worker is recovered exactly once** (§9). "A worker heartbeat lapse of 10 minutes
returns the file to QUEUED at most once; a second lapse marks it FAILED ``worker_lost``."
The bound matters: without it, a file that reliably kills its worker would be redelivered
forever, and the job would never reach a terminal state.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from pdfepub2md.orchestrator.states import (
    aggregate,
    check_file_transition,
    check_job_transition,
    is_job_terminal,
)
from pdfepub2md.orchestrator.store import JobStore
from pdfepub2md.queue.base import TaskQueue
from pdfepub2md.schemas import (
    FileRecord,
    FileState,
    FileTask,
    JobManifest,
    JobState,
    ReasonCode,
)

#: INTERFACES.md §8 bounds ``FileTask.attempt`` to 2, which is the same bound as §9's
#: "returns the file to QUEUED at most once" seen from the other side: attempt 1 is the
#: first delivery, attempt 2 is the one recovery.
MAX_ATTEMPTS = 2


@dataclass(frozen=True, slots=True)
class Recovery:
    """What :meth:`Orchestrator.recover_lost_workers` did on one sweep."""

    requeued: tuple[str, ...] = ()
    lost: tuple[str, ...] = ()


class Orchestrator:
    """Owns job and file state. The only writer of either."""

    def __init__(self, store: JobStore, queue: TaskQueue) -> None:
        self.store = store
        self.queue = queue

    # --- job lifecycle ------------------------------------------------------------

    def create_job(self, manifest: JobManifest) -> JobManifest:
        """Persist a new job and dispatch a task per queued file.

        Files already REJECTED at intake are not dispatched: §6 rejects them
        *pre-processing*, so there is nothing for a worker to do, and enqueuing them would
        make the queue depth lie about how much work remains.
        """
        self.store.create(manifest)
        manifest = self.store.set_job_state(manifest.job_id, JobState.VALIDATING)

        queued = [record for record in manifest.files if record.state is FileState.QUEUED]
        if not queued:
            # Every file was refused at intake. The job is terminal immediately, and
            # aggregate() will read that as FAILED — nothing succeeded.
            return self._settle(manifest.job_id)

        manifest = self.store.set_job_state(manifest.job_id, JobState.RUNNING)
        for record in queued:
            self.queue.enqueue(
                FileTask(job_id=manifest.job_id, file_sha256=record.file_sha256, attempt=1)
            )
        return manifest

    def cancel(self, job_id: UUID) -> JobManifest:
        """§6 permits cancellation from CREATED, VALIDATING or RUNNING only."""
        manifest = self.store.load(job_id)
        check_job_transition(manifest.state, JobState.CANCELLED)
        return self.store.set_job_state(job_id, JobState.CANCELLED)

    # --- worker reports -----------------------------------------------------------

    def report(
        self,
        job_id: UUID,
        file_sha256: str,
        state: FileState,
        reason: ReasonCode | None = None,
        **fields: object,
    ) -> JobManifest:
        """The transition report of INTERFACES.md §8.

        Validated against the state machine before it is written, so a worker reporting a
        transition §6 does not permit is refused rather than believed. §9 puts the
        orchestrator in this position precisely so no other component can corrupt state by
        being wrong about it.
        """
        manifest = self.store.load(job_id)
        record = self._record(manifest, file_sha256)
        check_file_transition(record.state, state)

        self.store.set_file_state(
            job_id, file_sha256, state, reason.value if reason else None, **fields
        )
        return self._settle(job_id)

    def _settle(self, job_id: UUID) -> JobManifest:
        """Recompute the job's terminal state, if every file has finished.

        Called after every file transition, and idempotent: a job already terminal stays
        put, because the transition check refuses to move it and there is nothing to
        recompute.
        """
        manifest = self.store.load(job_id)
        if is_job_terminal(manifest.state):
            return manifest

        terminal = aggregate([record.state for record in manifest.files])
        if terminal is None:
            return manifest

        if manifest.state is JobState.VALIDATING:
            # Every file was refused at intake, so the job never reached RUNNING. §6 does
            # not permit VALIDATING → FAILED directly; pass through RUNNING so the log
            # records the same path any other job takes.
            self.store.set_job_state(job_id, JobState.RUNNING)

        check_job_transition(self.store.load(job_id).state, terminal)
        return self.store.set_job_state(job_id, terminal)

    # --- recovery -----------------------------------------------------------------

    def recover_lost_workers(self, now: datetime | None = None) -> Recovery:
        """Apply §9's heartbeat rule to every lapsed lease.

        A first lapse returns the file to QUEUED and redelivers it. A second marks it FAILED
        ``worker_lost``: the file has now killed two workers, and a third delivery would
        most likely kill a third while the job waits forever for a terminal state.
        """
        requeued: list[str] = []
        lost: list[str] = []

        for task in self.queue.reclaim_expired(now):
            manifest = self.store.load(task.job_id)
            record = self._record(manifest, task.file_sha256)
            if record.state is not FileState.PROCESSING:
                # Finished between the lease lapsing and this sweep. Nothing to recover.
                continue

            if task.attempt >= MAX_ATTEMPTS:
                self.store.set_file_state(
                    task.job_id,
                    task.file_sha256,
                    FileState.FAILED,
                    ReasonCode.WORKER_LOST.value,
                )
                self._settle(task.job_id)
                lost.append(task.file_sha256)
                continue

            self.store.set_file_state(task.job_id, task.file_sha256, FileState.QUEUED)
            self.queue.enqueue(
                FileTask(
                    job_id=task.job_id,
                    file_sha256=task.file_sha256,
                    attempt=task.attempt + 1,
                )
            )
            requeued.append(task.file_sha256)

        return Recovery(requeued=tuple(requeued), lost=tuple(lost))

    # --- reads --------------------------------------------------------------------

    def status(self, job_id: UUID) -> JobManifest:
        return self.store.load(job_id)

    @staticmethod
    def _record(manifest: JobManifest, file_sha256: str) -> FileRecord:
        for record in manifest.files:
            if record.file_sha256 == file_sha256:
                return record
        raise KeyError(f"{file_sha256} is not part of job {manifest.job_id}")
