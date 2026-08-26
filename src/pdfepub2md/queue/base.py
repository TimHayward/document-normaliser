"""The task queue seam (INTERFACES.md §8).

ARCHITECTURE.md §5 deliberately binds no vendor: "Any at-least-once task queue; interface
defined in INTERFACES.md so the choice does not bind the architecture." This is that
interface, so the SQLite implementation can be swapped for Redis or SQS without the
orchestrator noticing.

**At-least-once, never at-most-once.** §5 states the constraint and the compensation
together: "the queue MUST deliver at least once and the pipeline is idempotent to absorb
duplicates". Every stage checks its output key before computing
(:func:`pdfepub2md.pipeline.run_stage`), so a duplicate delivery costs a little wasted
scheduling and nothing else — whereas a *lost* delivery silently drops a file from a job
that reports itself complete.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from pdfepub2md.schemas import FileTask


@dataclass(frozen=True, slots=True)
class Lease:
    """A claimed task, held until acknowledged or until its lease expires.

    The lease is what makes at-least-once work: a worker that dies mid-file never
    acknowledges, the lease lapses, and the task becomes claimable again. ARCHITECTURE.md
    §9 sets the lapse at 10 minutes (ASSUMPTION, RISKS.md R6).
    """

    lease_id: str
    """Identifies this *claim*, not the task.

    A new token on every claim, so a worker whose lease lapsed cannot refresh or acknowledge
    a task another worker has since taken over.
    """

    task: FileTask
    claimed_at: datetime
    expires_at: datetime


@runtime_checkable
class TaskQueue(Protocol):
    """At-least-once delivery of :class:`~pdfepub2md.schemas.FileTask` messages."""

    def enqueue(self, task: FileTask) -> None: ...

    def claim(self, now: datetime | None = None) -> Lease | None:
        """Take the next available task, or ``None`` if the queue is empty.

        Claiming is exclusive for the duration of the lease. A task whose lease has expired
        is available again regardless of who holds it, which is the whole recovery
        mechanism for a lost worker.
        """
        ...

    def heartbeat(self, lease_id: str, now: datetime | None = None) -> bool:
        """Extend a lease. Returns False if it had already lapsed and been reclaimed."""
        ...

    def acknowledge(self, lease_id: str) -> None:
        """Mark the task done. The only way a task leaves the queue."""
        ...

    def release(self, lease_id: str, now: datetime | None = None) -> None:
        """Give a task back immediately, without waiting for the lease to lapse."""
        ...

    def reclaim_expired(self, now: datetime | None = None) -> list[FileTask]:
        """Take tasks whose leases have lapsed off the queue and return them.

        Handed to the caller rather than made claimable again, because §9's recovery is not
        a plain redelivery: it increments the attempt, and the second lapse fails the file.
        The caller is the orchestrator, which either re-enqueues with a higher attempt or
        marks the file FAILED ``worker_lost`` — so nothing is dropped, and the retry bound
        is actually reachable.
        """
        ...

    def depth(self) -> int:
        """Tasks not yet acknowledged, claimed or otherwise."""
        ...
