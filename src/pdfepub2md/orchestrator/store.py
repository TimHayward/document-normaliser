"""Job manifest and event persistence (ARCHITECTURE.md §7).

Two files per job, and the distinction between them matters:

- ``jobs/{job_id}/manifest.json`` — the current state. Rewritten in place.
- ``jobs/{job_id}/events.ndjson`` — every transition, append-only.

§7 makes the event log append-only because the manifest answers "what is true now" and
loses its own history on every write. When a file ends up FAILED with ``worker_lost``, the
question is usually *how it got there*, and only the log can say.

Writes are serialised through a lock and land atomically. ARCHITECTURE.md §9 makes the
orchestrator the sole writer of manifest state, but "sole writer" is a single component,
not a single thread — the API and the worker-report endpoint both call into it concurrently.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from pdfepub2md.schemas import FileState, JobManifest, JobState
from pdfepub2md.store.atomic import replace_atomically
from pdfepub2md.store.layout import Storage


class JobNotFound(KeyError):
    """No manifest exists for that job id."""


@dataclass(frozen=True, slots=True)
class Event:
    """One recorded transition."""

    at: datetime
    kind: str
    detail: dict[str, object]

    def to_line(self) -> str:
        payload = {
            "at": self.at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "kind": self.kind,
            **self.detail,
        }
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)


class JobStore:
    """Reads and writes job manifests and their event logs."""

    def __init__(self, storage: Storage) -> None:
        self._storage = storage
        self._lock = threading.RLock()

    # --- manifests ----------------------------------------------------------------

    def create(self, manifest: JobManifest) -> JobManifest:
        with self._lock:
            directory = self._storage.job_dir(manifest.job_id)
            directory.mkdir(parents=True, exist_ok=True)
            self._write(manifest)
            self.append(
                manifest.job_id,
                "job_created",
                {"state": manifest.state.value, "files": len(manifest.files)},
            )
        return manifest

    def load(self, job_id: UUID) -> JobManifest:
        path = self._storage.manifest(job_id)
        if not path.exists():
            raise JobNotFound(str(job_id))
        return JobManifest.model_validate_json(path.read_text(encoding="utf-8"))

    def exists(self, job_id: UUID) -> bool:
        return self._storage.manifest(job_id).exists()

    def job_ids(self) -> list[UUID]:
        if not self._storage.jobs.exists():
            return []
        ids = []
        for directory in self._storage.jobs.iterdir():
            if not (directory / "manifest.json").exists():
                continue
            try:
                ids.append(UUID(directory.name))
            except ValueError:
                continue
        return ids

    def _write(self, manifest: JobManifest) -> None:
        """Atomically replace the manifest.

        Temp-and-rename because a reader polling job status must never observe a half
        written manifest — the UI polls this file, and a truncated read would surface as a
        validation error rather than as progress.
        """
        path = self._storage.manifest(manifest.job_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = manifest.model_dump_json(indent=2, exclude_none=True)

        handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".manifest-")
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as sink:
                sink.write(payload + "\n")
            replace_atomically(temp_name, path)
        except BaseException:
            Path(temp_name).unlink(missing_ok=True)
            raise

    # --- events -------------------------------------------------------------------

    def append(self, job_id: UUID, kind: str, detail: dict[str, object]) -> None:
        """Append one event. Never rewrites, never truncates."""
        path = self._storage.events(job_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        event = Event(at=datetime.now(UTC), kind=kind, detail=detail)
        with self._lock, path.open("a", encoding="utf-8", newline="\n") as sink:
            sink.write(event.to_line() + "\n")

    def events(self, job_id: UUID) -> list[dict[str, object]]:
        path = self._storage.events(job_id)
        if not path.exists():
            return []
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    # --- mutation -----------------------------------------------------------------

    def update(self, manifest: JobManifest) -> JobManifest:
        with self._lock:
            self._write(manifest)
        return manifest

    def set_job_state(self, job_id: UUID, state: JobState) -> JobManifest:
        with self._lock:
            manifest = self.load(job_id)
            manifest.state = state
            self._write(manifest)
            self.append(job_id, "job_state", {"state": state.value})
        return manifest

    def set_file_state(
        self,
        job_id: UUID,
        file_sha256: str,
        state: FileState,
        reason: str | None = None,
        **fields: object,
    ) -> JobManifest:
        with self._lock:
            manifest = self.load(job_id)
            for record in manifest.files:
                if record.file_sha256 != file_sha256:
                    continue
                record.state = state
                if reason is not None:
                    record.reason = reason  # type: ignore[assignment]
                for name, value in fields.items():
                    setattr(record, name, value)
                break
            self._write(manifest)
            self.append(
                job_id,
                "file_state",
                {
                    "file_sha256": file_sha256,
                    "state": state.value,
                    **({"reason": reason} if reason else {}),
                },
            )
        return manifest

    def terminal_at(self, job_id: UUID) -> datetime | None:
        """When the job reached a terminal state, from the event log.

        Read from the log rather than stored on the manifest because the manifest records
        only what is true now. The lifecycle rules of §7 are expressed as "terminal state
        plus a grace window", so the *time* of that transition is what they need, and the
        append-only log is the only place it survives.
        """
        from pdfepub2md.orchestrator.states import TERMINAL_JOB_STATES

        terminal = {state.value for state in TERMINAL_JOB_STATES}
        for event in reversed(self.events(job_id)):
            if event.get("kind") == "job_state" and event.get("state") in terminal:
                return datetime.strptime(str(event["at"]), "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=UTC
                )
        return None
