"""The SQLite task queue (INTERFACES.md §8, ARCHITECTURE.md §5).

§5's constraint: "the queue MUST deliver at least once and the pipeline is idempotent to
absorb duplicates". These tests exercise the properties that make that true — exclusive
claiming, leases that lapse, and acknowledgement as the only way out.
"""

from __future__ import annotations

import hashlib
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from pdfepub2md.queue import DEFAULT_LEASE_SECONDS, SqliteQueue, TaskQueue
from pdfepub2md.schemas import FileTask

SHA = "a" * 64


@pytest.fixture
def queue(tmp_path: Path) -> SqliteQueue:
    return SqliteQueue(tmp_path / "queue.db")


def task(seed: str = "a", attempt: int = 1) -> FileTask:
    """A task with a valid hex sha, since the schema pins the pattern."""
    digest = hashlib.sha256(seed.encode()).hexdigest()
    return FileTask(job_id=uuid4(), file_sha256=digest, attempt=attempt)


def test_it_satisfies_the_seam(queue: SqliteQueue) -> None:
    """ARCHITECTURE.md §5 binds no vendor, so the implementation must stay swappable."""
    assert isinstance(queue, TaskQueue)


def test_a_task_survives_enqueue_and_claim(queue: SqliteQueue) -> None:
    original = task()
    queue.enqueue(original)

    lease = queue.claim()
    assert lease is not None
    assert lease.task == original


def test_an_empty_queue_yields_nothing(queue: SqliteQueue) -> None:
    assert queue.claim() is None


def test_tasks_are_delivered_in_order(queue: SqliteQueue) -> None:
    first, second = task("a"), task("b")
    queue.enqueue(first)
    queue.enqueue(second)

    assert queue.claim().task == first  # type: ignore[union-attr]
    assert queue.claim().task == second  # type: ignore[union-attr]


def test_a_claimed_task_is_not_offered_again(queue: SqliteQueue) -> None:
    """Exclusivity while the lease holds. Two workers on one file would each write the same
    stage outputs — harmless, since the stages are idempotent — but their state reports
    would race."""
    queue.enqueue(task())
    assert queue.claim() is not None
    assert queue.claim() is None


def test_acknowledgement_is_the_only_way_out(queue: SqliteQueue) -> None:
    queue.enqueue(task())
    lease = queue.claim()
    assert lease is not None
    assert queue.depth() == 1, "a claimed task is still owed"

    queue.acknowledge(lease.lease_id)
    assert queue.depth() == 0


def test_a_released_task_is_immediately_claimable(queue: SqliteQueue) -> None:
    """For a worker that knows it cannot proceed and need not make the job wait out a
    ten-minute lease."""
    queue.enqueue(task())
    lease = queue.claim()
    assert lease is not None

    queue.release(lease.lease_id)
    assert queue.claim() is not None


# --- leases ---------------------------------------------------------------------------


def test_a_lapsed_lease_makes_the_task_claimable(queue: SqliteQueue) -> None:
    """The whole recovery mechanism: a worker that dies never acknowledges, so the lease
    lapses and the task comes back."""
    queue.enqueue(task())
    assert queue.claim() is not None

    later = datetime.now(UTC) + timedelta(seconds=DEFAULT_LEASE_SECONDS + 1)
    assert queue.claim(now=later) is not None


def test_a_heartbeat_holds_the_lease(queue: SqliteQueue) -> None:
    """A worker still making progress on a long file must not be declared lost."""
    queue.enqueue(task())
    lease = queue.claim()
    assert lease is not None

    nearly = datetime.now(UTC) + timedelta(seconds=DEFAULT_LEASE_SECONDS - 10)
    assert queue.heartbeat(lease.lease_id, now=nearly)
    assert queue.claim(now=nearly + timedelta(seconds=20)) is None


def test_a_heartbeat_on_a_lapsed_lease_reports_failure(queue: SqliteQueue) -> None:
    """A worker seeing False must stop: another may already hold the task, and two workers
    reporting state for one file is the race the lease exists to prevent."""
    queue.enqueue(task())
    lease = queue.claim()
    assert lease is not None

    later = datetime.now(UTC) + timedelta(seconds=DEFAULT_LEASE_SECONDS + 1)
    queue.claim(now=later)
    assert not queue.heartbeat(lease.lease_id, now=later)


def test_reclaiming_removes_the_task_and_hands_it_over(queue: SqliteQueue) -> None:
    """§9's recovery increments the attempt, so the stale row must not remain claimable.

    A regression test with a history: leaving it claimable meant the orchestrator's
    replacement and the original both sat in the queue, a worker taking the original saw
    ``attempt`` back at 1, and the retry bound was never reached — a file that killed
    workers would have been redelivered forever.
    """
    queue.enqueue(task())
    queue.claim()

    later = datetime.now(UTC) + timedelta(seconds=DEFAULT_LEASE_SECONDS + 1)
    reclaimed = queue.reclaim_expired(now=later)

    assert len(reclaimed) == 1
    assert queue.depth() == 0
    assert queue.claim(now=later) is None


def test_reclaiming_leaves_live_leases_alone(queue: SqliteQueue) -> None:
    queue.enqueue(task())
    queue.claim()
    assert queue.reclaim_expired() == []


def test_an_unclaimed_task_is_never_reclaimed(queue: SqliteQueue) -> None:
    """It was never delivered, so there is no worker to have lost."""
    queue.enqueue(task())
    later = datetime.now(UTC) + timedelta(hours=1)
    assert queue.reclaim_expired(now=later) == []
    assert queue.depth() == 1


# --- concurrency ----------------------------------------------------------------------


def test_concurrent_claims_never_hand_out_the_same_task(tmp_path: Path) -> None:
    """The one genuinely hard part of a queue.

    Twenty tasks, eight threads racing. Doing the claim as a single guarded ``UPDATE`` in
    the database rather than a select-then-update in Python is what makes this safe.
    """
    queue = SqliteQueue(tmp_path / "race.db")
    for index in range(20):
        queue.enqueue(task(str(index)))

    claimed: list[str] = []
    guard = threading.Lock()

    def drain() -> None:
        while True:
            lease = queue.claim()
            if lease is None:
                return
            with guard:
                claimed.append(lease.lease_id)
            queue.acknowledge(lease.lease_id)

    threads = [threading.Thread(target=drain) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(claimed) == 20
    assert len(set(claimed)) == 20, "a task was handed to more than one worker"
    assert queue.depth() == 0


def test_the_queue_survives_a_restart(tmp_path: Path) -> None:
    """Durability is why this is SQLite rather than an in-memory deque: a restart mid-job
    must not silently drop the files still owed."""
    path = tmp_path / "durable.db"
    first = SqliteQueue(path)
    original = task()
    first.enqueue(original)
    first.close()

    second = SqliteQueue(path)
    lease = second.claim()
    assert lease is not None
    assert lease.task == original
