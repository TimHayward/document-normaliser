"""Retention and deletion (ARCHITECTURE.md §7, WP02).

§7's three schedules, and they are deliberately different:

- ``/work`` page images and stage outputs — deleted at the owning job's terminal state plus
  72 hours.
- ``/blobs`` sources — deleted 30 days after the *last* referencing job goes terminal.
- ``/out`` — kept until the user deletes it. Never touched here.

§7 is explicit about why the first one matters: "Deletion is a hard requirement for page
images because they may contain the most sensitive renderings of user content." A scanned
page image is the closest thing the system holds to a photograph of the source, and the
72-hour window exists only so a failure can be inspected.

The blob rule says *last* referencing job for a reason. Blobs are content-addressed and
deduplicated (§7), so one file can serve many jobs; deleting on the first job's expiry
would pull the source out from under every other job that shares it.

All figures are ASSUMPTION, escalated as RISKS.md R7.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from pdfepub2md.orchestrator.store import JobStore
from pdfepub2md.store.layout import Storage

#: §7's grace windows (ASSUMPTION, RISKS.md R7).
WORK_GRACE_HOURS = 72
BLOB_RETENTION_DAYS = 30


@dataclass(frozen=True, slots=True)
class Sweep:
    """What one lifecycle pass removed."""

    work_removed: tuple[str, ...] = field(default=())
    blobs_removed: tuple[str, ...] = field(default=())

    @property
    def total(self) -> int:
        return len(self.work_removed) + len(self.blobs_removed)


class Lifecycle:
    """Applies §7's retention schedules."""

    def __init__(
        self,
        storage: Storage,
        store: JobStore,
        work_grace_hours: int = WORK_GRACE_HOURS,
        blob_retention_days: int = BLOB_RETENTION_DAYS,
    ) -> None:
        self._storage = storage
        self._store = store
        self._work_grace = timedelta(hours=work_grace_hours)
        self._blob_retention = timedelta(days=blob_retention_days)

    def sweep(self, now: datetime | None = None) -> Sweep:
        """Delete everything whose retention window has closed.

        Idempotent, so it is safe to run on a timer: a second pass finds nothing left to
        remove and reports an empty sweep.
        """
        moment = now or datetime.now(UTC)
        expiries = self._expiries()

        return Sweep(
            work_removed=self._sweep_work(moment, expiries),
            blobs_removed=self._sweep_blobs(moment, expiries),
        )

    def _expiries(self) -> dict[str, datetime | None]:
        """The latest terminal time across the jobs referencing each file.

        ``None`` means at least one referencing job is still live, which pins the file
        regardless of how long ago its other jobs finished.
        """
        finished: dict[str, datetime] = {}
        pinned: set[str] = set()

        for job_id in self._store.job_ids():
            try:
                manifest = self._store.load(job_id)
            except KeyError:
                continue
            terminal = self._store.terminal_at(job_id)

            for record in manifest.files:
                sha = record.file_sha256
                if terminal is None:
                    pinned.add(sha)
                    continue
                previous = finished.get(sha)
                finished[sha] = terminal if previous is None else max(previous, terminal)

        # A single live job pins the file, however long ago its other jobs finished.
        expiries: dict[str, datetime | None] = dict(finished)
        for sha in pinned:
            expiries[sha] = None
        return expiries

    def _sweep_work(self, now: datetime, expiries: dict[str, datetime | None]) -> tuple[str, ...]:
        """Remove ``/work/{sha}`` once its job has been terminal for the grace window."""
        if not self._storage.work.exists():
            return ()

        removed: list[str] = []
        for directory in self._storage.work.iterdir():
            if not directory.is_dir():
                continue
            terminal = expiries.get(directory.name, _UNKNOWN)
            if terminal is _UNKNOWN:
                # No job references it. Orphaned work from a job whose manifest is gone;
                # left alone, because deleting on an absence is how a bug becomes data loss.
                continue
            if terminal is None or now - terminal < self._work_grace:
                continue
            shutil.rmtree(directory, ignore_errors=True)
            removed.append(directory.name)
        return tuple(removed)

    def _sweep_blobs(self, now: datetime, expiries: dict[str, datetime | None]) -> tuple[str, ...]:
        """Remove a source blob 30 days after the last job referencing it went terminal."""
        if not self._storage.blobs.exists():
            return ()

        removed: list[str] = []
        for path in self._storage.blobs.iterdir():
            if not path.is_file() or path.name.startswith("."):
                continue
            terminal = expiries.get(path.name, _UNKNOWN)
            if terminal is _UNKNOWN or terminal is None:
                continue
            if now - terminal < self._blob_retention:
                continue
            path.unlink(missing_ok=True)
            removed.append(path.name)
        return tuple(removed)


#: Distinguishes "no job references this" from "a job references it but is still running".
#: Both are reasons not to delete, but only the second is a *retention* decision — the
#: first is an unknown, and deleting on an unknown is how a bug becomes data loss.
_UNKNOWN = object()
