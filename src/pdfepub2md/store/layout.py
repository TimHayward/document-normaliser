"""The storage layout of ARCHITECTURE.md §7.

```
/data
  /blobs/{sha256}                      source files, content-addressed, deduplicated
  /jobs/{job_id}/manifest.json         JobManifest
  /jobs/{job_id}/events.ndjson         append-only state transitions
  /work/{file_sha}/pages/{n}/render.png        rasterised page (OCR and vision routes)
  /work/{file_sha}/pages/{n}/{stage}.json      stage outputs
  /out/{file_sha}/{stem}.md
  /out/{file_sha}/{stem}.metadata.json
```

§7 also notes the layout maps 1:1 onto an object store, path becoming key — so nothing
here may depend on directories being real, beyond creating them.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Storage:
    """Roots for the four storage areas. Their lifecycles differ (§7): ``work`` is
    deleted 72 hours after the owning job goes terminal, ``blobs`` 30 days after the
    last referencing job, and ``out`` persists until the user deletes it."""

    root: Path

    @property
    def blobs(self) -> Path:
        return self.root / "blobs"

    @property
    def jobs(self) -> Path:
        return self.root / "jobs"

    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def out(self) -> Path:
        return self.root / "out"

    def blob(self, file_sha256: str) -> Path:
        return self.blobs / file_sha256

    def job_dir(self, job_id: UUID) -> Path:
        return self.jobs / str(job_id)

    def manifest(self, job_id: UUID) -> Path:
        return self.job_dir(job_id) / "manifest.json"

    def events(self, job_id: UUID) -> Path:
        return self.job_dir(job_id) / "events.ndjson"

    def file_work(self, file_sha256: str) -> Path:
        return self.work / file_sha256

    def page_dir(self, file_sha256: str, page: int) -> Path:
        return self.file_work(file_sha256) / "pages" / str(page)

    def item_dir(self, file_sha256: str, item_id: str) -> Path:
        """EPUB counterpart of :meth:`page_dir`.

        §7 lists only ``pages/`` because it illustrates the PDF path; spine items need
        the same per-unit workspace, so they mirror it under ``items/`` rather than
        being crowded into a page numbering they do not have.
        """
        return self.file_work(file_sha256) / "items" / _safe_component(item_id)

    def render(self, file_sha256: str, page: int) -> Path:
        """The rasterised page, retained for possible vision escalation (PIPELINE.md §5).

        §7 makes deletion of these a hard requirement: they may carry the most sensitive
        rendering of user content.
        """
        return self.page_dir(file_sha256, page) / "render.png"

    def out_dir(self, file_sha256: str) -> Path:
        return self.out / file_sha256

    def ensure(self) -> Storage:
        for path in (self.blobs, self.jobs, self.work, self.out):
            path.mkdir(parents=True, exist_ok=True)
        return self


def _safe_component(value: str) -> str:
    """Make an EPUB item id safe as a single path component.

    Item ids come from a user-supplied OPF and are not constrained to be path-safe;
    a traversal attempt must not escape the workspace.
    """
    cleaned = "".join(
        character if character.isalnum() or character in "-_" else "_" for character in value
    )
    return cleaned or "_"
