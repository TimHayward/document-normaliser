"""The web UI (WP12).

BUILD_PLAN.md calls this "a thin client over defined APIs; no architectural freedom", and
it is built that way: every route here reads through the orchestrator or the job store and
writes only by calling the same intake the JSON API calls. The UI has no privileged path.

Server-rendered, with a meta-refresh while a job is live. WP12's deliverable mentions htmx,
but a page that refreshes itself until the job is terminal needs no JavaScript at all, and
the smaller surface is worth more here than the partial updates would be.

What the UI must actually get right, from WP12's acceptance: the four flags round-trip into
the manifest, a COMPLETED_WITH_ERRORS job renders per-file reasons, and downloads deliver
the emitted artefacts byte-identically. The third is why downloads redirect to the API's
file route rather than re-reading anything here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from pdfepub2md import APPLICATION
from pdfepub2md.api.app import Deps, Services
from pdfepub2md.api.intake import MAX_FILES_PER_BUNDLE, BundleTooLarge, Upload
from pdfepub2md.orchestrator import JobNotFound, is_job_terminal
from pdfepub2md.schemas import FileRecord, FileState, JobFlags, JobManifest, JobState

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

#: Plain-English gloss per reason code. The code is what the sidecar records and what an
#: operator greps for; the sentence is what makes the page usable by someone who has not
#: read PIPELINE.md.
REASON_HELP: dict[str, str] = {
    "limit_exceeded": "Larger than the per-file limit.",
    "type_sniff_failed": "The contents are neither a PDF nor an EPUB, whatever the name says.",
    "drm_protected": "Carries DRM. The system never attempts to circumvent it.",
    "encrypted_no_password": "Encrypted, and no password was supplied with the upload.",
    "pdf_parse_error": "The PDF could not be read.",
    "epub_parse_error": "The EPUB container or its OPF could not be read.",
    "text_extract_error": "The text could not be extracted from this file.",
    "vision_failed": "The vision path could not transcribe a page.",
    "vision_refused": "The endpoint declined to transcribe a page.",
    "vision_disabled": "A page needed the vision path, which this job had switched off.",
    "assemble_error": "The document could not be assembled.",
    "worker_lost": "The worker handling this file stopped responding twice.",
    "archive_bomb": "The archive declares an implausible expansion.",
}

_STATE_CSS = {
    FileState.SUCCEEDED: "ok",
    FileState.PROCESSING: "warn",
    FileState.QUEUED: "muted",
    FileState.FAILED: "bad",
    FileState.REJECTED: "bad",
}

_JOB_CSS = {
    JobState.COMPLETED: "ok",
    JobState.COMPLETED_WITH_ERRORS: "warn",
    JobState.FAILED: "bad",
    JobState.CANCELLED: "muted",
}

_PAGE_CSS = {"ok": "ok", "low_confidence": "warn", "suspect": "bad", "failed": "bad"}


@dataclass
class PageBadge:
    number: int
    status: str
    css: str


@dataclass
class Row:
    """One file, prepared for the template."""

    record: FileRecord
    css: str
    explanation: str
    downloadable: bool
    has_sidecar: bool
    pages: list[PageBadge] = field(default_factory=list)


router = APIRouter(prefix="/ui", tags=["ui"])


@router.get("", response_class=HTMLResponse)
async def index(request: Request, services: Deps) -> Any:
    recent = []
    for job_id in services.store.job_ids():
        try:
            manifest = services.store.load(job_id)
        except JobNotFound:
            continue
        recent.append(_summary(manifest))
    recent.sort(key=lambda item: item.created_at, reverse=True)

    return templates.TemplateResponse(
        request,
        "upload.html",
        {
            "application": APPLICATION,
            "jobs": recent[:20],
            "max_files": MAX_FILES_PER_BUNDLE,
        },
    )


@router.post("/jobs")
async def submit(  # type: ignore[no-untyped-def]
    services: Deps,
    files: Annotated[list[UploadFile], File()],
    allow_vision: Annotated[str | None, Form()] = None,
    strict: Annotated[str | None, Form()] = None,
    double_pass: Annotated[str | None, Form()] = None,
    sidecar_always: Annotated[str | None, Form()] = None,
):
    """Accept the form and hand it to the same intake the JSON API uses.

    Checkboxes arrive as a present-or-absent field rather than a boolean, so each flag is
    the presence test. Building :class:`JobFlags` here — rather than a UI-shaped dict —
    is what makes WP12's "all four flags round-trip into the JobManifest" true by
    construction.
    """
    flags = JobFlags(
        allow_vision=allow_vision is not None,
        strict=strict is not None,
        double_pass=double_pass is not None,
        sidecar="always" if sidecar_always is not None else "auto",
    )
    uploads = [
        Upload(filename=item.filename or "unnamed", stream=item.file) for item in files
    ]

    try:
        manifest = services.intake.accept(uploads, flags)
    except BundleTooLarge as error:
        raise HTTPException(status_code=413, detail=str(error)) from error

    created = services.orchestrator.create_job(manifest)
    return RedirectResponse(f"/ui/jobs/{created.job_id}", status_code=303)


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
async def job(request: Request, services: Deps, job_id: UUID) -> Any:
    try:
        manifest = services.store.load(job_id)
    except JobNotFound as error:
        raise HTTPException(status_code=404, detail=f"no such job {job_id}") from error

    return templates.TemplateResponse(
        request,
        "job.html",
        {
            "application": APPLICATION,
            "manifest": manifest,
            "job_css": _JOB_CSS.get(manifest.state, "muted"),
            "terminal": is_job_terminal(manifest.state),
            "rows": [_row(services, manifest, record) for record in manifest.files],
            "events": _events(services, job_id),
        },
    )


def _row(services: Services, manifest: JobManifest, record: FileRecord) -> Row:
    directory = services.storage.out_dir(record.file_sha256)
    succeeded = record.state is FileState.SUCCEEDED
    return Row(
        record=record,
        css=_STATE_CSS.get(record.state, "muted"),
        explanation=REASON_HELP.get(record.reason.value if record.reason else "", ""),
        downloadable=succeeded and any(directory.glob("*.md")),
        has_sidecar=succeeded and any(directory.glob("*.metadata.json")),
        pages=_pages(directory) if succeeded else [],
    )


def _pages(directory: Path) -> list[PageBadge]:
    """Per-page status badges, read from the sidecar.

    WP12's deliverable calls for "per-page status badges from the sidecar-equivalent status
    stream". The sidecar is the status stream: PIPELINE.md §10 writes one exactly when
    something is not ``ok``, so a file with no sidecar has no badges to show — and that
    absence is itself the signal that every page was clean.
    """
    import json

    sidecars = sorted(directory.glob("*.metadata.json"))
    if not sidecars:
        return []
    try:
        payload = json.loads(sidecars[0].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []

    badges = []
    for entry in payload.get("pages", []) or []:
        status = str(entry.get("status", "ok"))
        badges.append(
            PageBadge(
                number=int(entry.get("page", 0)),
                status=status,
                css=_PAGE_CSS.get(status, "muted"),
            )
        )
    return badges


def _events(services: Services, job_id: UUID) -> list[dict[str, Any]]:
    prepared = []
    for event in services.store.events(job_id):
        detail = {k: v for k, v in event.items() if k not in ("at", "kind")}
        prepared.append(
            {
                "at": str(event.get("at", "")),
                "kind": str(event.get("kind", "")),
                "detail": ", ".join(f"{k}={v}" for k, v in detail.items()),
            }
        )
    return prepared


@dataclass(frozen=True, slots=True)
class JobSummary:
    """One row of the recent-jobs list.

    A view object rather than a decorated :class:`JobManifest`: the manifest is an
    INTERFACES.md payload with ``extra="forbid"``, and hanging presentation state off it
    would either be rejected or quietly corrupt the contract the schemas exist to protect.
    """

    job_id: UUID
    state: JobState
    css: str
    created_at: Any
    file_count: int


def _summary(manifest: JobManifest) -> JobSummary:
    return JobSummary(
        job_id=manifest.job_id,
        state=manifest.state,
        css=_JOB_CSS.get(manifest.state, "muted"),
        created_at=manifest.created_at,
        file_count=len(manifest.files),
    )
