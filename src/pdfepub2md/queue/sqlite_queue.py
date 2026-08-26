"""SQLite-backed at-least-once queue.

Chosen so a single-host deployment needs no broker. SQLite gives the two properties the
:class:`~pdfepub2md.queue.base.TaskQueue` contract actually needs — durability across a
restart, and an atomic claim — without a second process to run and monitor.

The claim is a single ``UPDATE … WHERE`` guarded by an immediate transaction, so two
workers racing for the same row cannot both win. That is the only genuinely hard part of a
queue, and doing it in the database rather than in Python is what keeps it correct.

Leases, not deletions: a task is removed only on acknowledgement. A worker that dies
holding a lease loses it by expiry and the task becomes claimable again, which is what
makes delivery at-least-once rather than at-most-once.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from pdfepub2md.queue.base import Lease
from pdfepub2md.schemas import FileTask

#: ARCHITECTURE.md §9's heartbeat lapse (ASSUMPTION, escalated as RISKS.md R6).
DEFAULT_LEASE_SECONDS = 600

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id       TEXT    NOT NULL,
    file_sha256  TEXT    NOT NULL,
    attempt      INTEGER NOT NULL,
    lease_token  TEXT,
    claimed_at   TEXT,
    expires_at   TEXT,
    enqueued_at  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS tasks_available ON tasks (expires_at, id);
"""


def _now(value: datetime | None) -> datetime:
    return value or datetime.now(UTC)


def _stamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


class SqliteQueue:
    """TaskQueue over a SQLite file."""

    def __init__(self, path: Path, lease_seconds: int = DEFAULT_LEASE_SECONDS) -> None:
        self.path = path
        self.lease_seconds = lease_seconds
        self._local = threading.local()
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        """One connection per thread.

        SQLite connections are not safe to share across threads, and the API serves
        requests from a pool. ``isolation_level=None`` puts transaction control in our
        hands, which the claim needs — an implicit transaction would not give the
        ``BEGIN IMMEDIATE`` that makes concurrent claims exclusive.
        """
        connection = getattr(self._local, "connection", None)
        if connection is None:
            connection = sqlite3.connect(self.path, isolation_level=None, timeout=30)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA busy_timeout=30000")
            self._local.connection = connection
        return connection

    # --- producing ----------------------------------------------------------------

    def enqueue(self, task: FileTask) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO tasks (job_id, file_sha256, attempt, enqueued_at) "
                "VALUES (?, ?, ?, ?)",
                (str(task.job_id), task.file_sha256, task.attempt, _stamp(_now(None))),
            )

    # --- consuming ----------------------------------------------------------------

    def claim(self, now: datetime | None = None) -> Lease | None:
        """Atomically take the next available task.

        Available means never claimed, or claimed with a lapsed lease. The whole operation
        runs inside ``BEGIN IMMEDIATE`` so two workers cannot select the same row and both
        proceed to update it — the second blocks on the write lock and then re-reads.
        """
        moment = _now(now)
        expires = moment + timedelta(seconds=self.lease_seconds)
        connection = self._connect()

        connection.execute("BEGIN IMMEDIATE")
        try:
            row = connection.execute(
                "SELECT id, job_id, file_sha256, attempt FROM tasks "
                "WHERE expires_at IS NULL OR expires_at <= ? "
                "ORDER BY id LIMIT 1",
                (_stamp(moment),),
            ).fetchone()
            if row is None:
                connection.execute("COMMIT")
                return None

            token = uuid4().hex
            connection.execute(
                "UPDATE tasks SET lease_token = ?, claimed_at = ?, expires_at = ? "
                "WHERE id = ?",
                (token, _stamp(moment), _stamp(expires), row["id"]),
            )
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise

        return Lease(
            lease_id=token,
            task=FileTask(
                job_id=UUID(row["job_id"]),
                file_sha256=row["file_sha256"],
                attempt=row["attempt"],
            ),
            claimed_at=moment,
            expires_at=expires,
        )

    def heartbeat(self, lease_id: str, now: datetime | None = None) -> bool:
        """Push the lease out. False means this lease is no longer the live one.

        Matched on the lease *token*, not the row id. A task that lapsed and was re-claimed
        keeps its row, so an id-keyed heartbeat would let the dead worker refresh a lease
        the new worker now holds — and both would believe they owned the file. The token
        changes on every claim, so exactly one holder can ever succeed.

        A worker that sees False must stop: continuing would mean two workers reporting
        state for one file. The stages are idempotent so their outputs would agree, but the
        state reports would race.
        """
        moment = _now(now)
        expires = moment + timedelta(seconds=self.lease_seconds)
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE tasks SET expires_at = ? WHERE lease_token = ? AND expires_at > ?",
                (_stamp(expires), lease_id, _stamp(moment)),
            )
        return cursor.rowcount > 0

    def acknowledge(self, lease_id: str) -> None:
        """Remove the task, but only on behalf of the lease that currently holds it."""
        with self._connect() as connection:
            connection.execute("DELETE FROM tasks WHERE lease_token = ?", (lease_id,))

    def release(self, lease_id: str, now: datetime | None = None) -> None:
        del now
        with self._connect() as connection:
            connection.execute(
                "UPDATE tasks SET lease_token = NULL, claimed_at = NULL, expires_at = NULL "
                "WHERE lease_token = ?",
                (lease_id,),
            )

    def reclaim_expired(self, now: datetime | None = None) -> list[FileTask]:
        """Take lapsed tasks off the queue and hand them to the caller.

        Removed rather than returned to the available pool. §9's recovery is not a plain
        redelivery — it increments the attempt, and the second lapse fails the file instead
        of retrying it. Leaving the original row claimable would mean the orchestrator's
        replacement task and the stale one both sat in the queue, and a worker taking the
        stale one would see ``attempt`` back at 1, so the bound would never be reached and
        a file that kills workers would be redelivered forever.

        The caller is the orchestrator, and it either re-enqueues with an incremented
        attempt or marks the file FAILED, so nothing is dropped.
        """
        moment = _now(now)
        connection = self._connect()
        connection.execute("BEGIN IMMEDIATE")
        try:
            rows = connection.execute(
                "SELECT id, job_id, file_sha256, attempt FROM tasks "
                "WHERE expires_at IS NOT NULL AND expires_at <= ?",
                (_stamp(moment),),
            ).fetchall()
            if rows:
                connection.execute(
                    "DELETE FROM tasks WHERE expires_at IS NOT NULL AND expires_at <= ?",
                    (_stamp(moment),),
                )
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise

        return [
            FileTask(
                job_id=UUID(row["job_id"]),
                file_sha256=row["file_sha256"],
                attempt=row["attempt"],
            )
            for row in rows
        ]

    def depth(self) -> int:
        with self._connect() as connection:
            row = connection.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()
        return int(row["n"])

    def close(self) -> None:
        connection = getattr(self._local, "connection", None)
        if connection is not None:
            connection.close()
            self._local.connection = None
