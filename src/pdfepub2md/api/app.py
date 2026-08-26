"""The Upload API and job status endpoints (PIPELINE.md §1, INTERFACES.md §8; WP03/WP04).

Endpoints, all of them thin:

- ``POST /jobs`` — accept a bundle, return the JobManifest.
- ``GET  /jobs/{id}`` — current manifest and states.
- ``GET  /jobs/{id}/events`` — the append-only transition log.
- ``POST /jobs/{id}/cancel``
- ``POST /internal/files/{sha}/state`` — the worker transition report of INTERFACES.md §8.
- ``GET  /jobs/{id}/files/{sha}/output`` — download the emitted Markdown or its sidecar.

The route handlers hold no logic beyond translating HTTP to a call on the orchestrator.
ARCHITECTURE.md §9 makes the orchestrator the sole writer of state, and a handler that
"just" adjusted a record would quietly become a second writer.

``/internal`` is named, not secured. ARCHITECTURE.md §2 puts authentication out of scope
("the design assumes a single authenticated tenant"), so the prefix marks intent for
whatever fronts this rather than implementing a boundary it would be misleading to claim.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from pdfepub2md import APPLICATION
from pdfepub2md.api.intake import BundleTooLarge, Intake, Upload
from pdfepub2md.orchestrator import IllegalTransition, JobNotFound, JobStore, Orchestrator
from pdfepub2md.queue import SqliteQueue
from pdfepub2md.schemas import FileState, JobFlags, JobManifest, ReasonCode, StateReport
from pdfepub2md.store.layout import Storage


@dataclass
class Services:
    """Everything the routes need, constructed once per app.

    Held together rather than as module globals so tests can build an app over a temporary
    directory without the routes reaching for process-wide state.
    """

    storage: Storage
    store: JobStore
    queue: SqliteQueue
    orchestrator: Orchestrator
    intake: Intake

    @classmethod
    def build(cls, data_dir: Path) -> Services:
        storage = Storage(data_dir).ensure()
        store = JobStore(storage)
        queue = SqliteQueue(data_dir / "queue.db")
        return cls(
            storage=storage,
            store=store,
            queue=queue,
            orchestrator=Orchestrator(store, queue),
            intake=Intake(storage=storage),
        )


def get_services(request: Request) -> Services:
    """The app's services, read off application state.

    Defined at module level, not inside the factory. ``from __future__ import annotations``
    turns every annotation into a string, and FastAPI resolves those against *module*
    globals — a dependency alias closed over inside the factory is invisible to it, and the
    parameter silently degrades into an expected query parameter.
    """
    return request.app.state.services  # type: ignore[no-any-return]


#: The dependency every route takes.
Deps = Annotated[Services, Depends(get_services)]


def create_app(data_dir: Path = Path("data")) -> FastAPI:
    """Build the application over *data_dir*."""
    services = Services.build(data_dir)
    app = FastAPI(title=APPLICATION, version="0.1.0")
    app.state.services = services

    # --- jobs -------------------------------------------------------------------

    @app.post("/jobs", status_code=201)
    async def create_job(  # type: ignore[no-untyped-def]
        services: Deps,
        files: Annotated[list[UploadFile], File()],
        allow_vision: Annotated[bool, Form()] = True,
        strict: Annotated[bool, Form()] = False,
        double_pass: Annotated[bool, Form()] = False,
        sidecar: Annotated[str, Form()] = "auto",
        password: Annotated[str | None, Form()] = None,
    ):
        """Accept a bundle. Individual files may be refused; the job proceeds regardless."""
        if not files:
            raise HTTPException(status_code=400, detail="no files supplied")

        flags = JobFlags(
            allow_vision=allow_vision,
            strict=strict,
            double_pass=double_pass,
            sidecar=sidecar,  # type: ignore[arg-type]
        )
        uploads = [
            Upload(filename=item.filename or "unnamed", stream=item.file, password=password)
            for item in files
        ]

        try:
            manifest = services.intake.accept(uploads, flags)
        except BundleTooLarge as error:
            # The bundle was never a valid request, unlike a single oversized file which is
            # refused individually (ARCHITECTURE.md §6).
            raise HTTPException(status_code=413, detail=str(error)) from error

        return _json(services.orchestrator.create_job(manifest), status=201)

    @app.get("/jobs/{job_id}")
    async def get_job(services: Deps, job_id: UUID):  # type: ignore[no-untyped-def]
        return _json(_load(services, job_id))

    @app.get("/jobs/{job_id}/events")
    async def get_events(services: Deps, job_id: UUID):  # type: ignore[no-untyped-def]
        """The append-only log. The manifest says what is true now; this says how it got
        there, which is the question a ``worker_lost`` file actually raises."""
        _load(services, job_id)
        return JSONResponse(services.store.events(job_id))

    @app.post("/jobs/{job_id}/cancel")
    async def cancel_job(services: Deps, job_id: UUID):  # type: ignore[no-untyped-def]
        _load(services, job_id)
        try:
            return _json(services.orchestrator.cancel(job_id))
        except IllegalTransition as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    # --- worker reports ---------------------------------------------------------

    @app.post("/internal/files/{file_sha256}/state")
    async def report_state(  # type: ignore[no-untyped-def]
        services: Deps, file_sha256: str, report: StateReport
    ):
        """INTERFACES.md §8's transition report.

        A transition the state machine forbids is a 409, not a silent correction: §9 puts
        the orchestrator here precisely so a worker that is wrong about state cannot make
        the manifest wrong too.
        """
        _load(services, report.job_id)
        try:
            manifest = services.orchestrator.report(
                report.job_id, file_sha256, report.state, report.reason
            )
        except IllegalTransition as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        return _json(manifest)

    # --- downloads --------------------------------------------------------------

    @app.get("/jobs/{job_id}/files/{file_sha256}/output")
    async def download(  # type: ignore[no-untyped-def]
        services: Deps, job_id: UUID, file_sha256: str, sidecar: bool = False
    ):
        """Serve the emitted artefact byte-identically.

        WP12's acceptance is that "downloads deliver the emitted artefacts byte-identical",
        so this streams the file from ``/out`` rather than re-rendering anything.
        """
        manifest = _load(services, job_id)
        record = next(
            (item for item in manifest.files if item.file_sha256 == file_sha256), None
        )
        if record is None:
            raise HTTPException(status_code=404, detail="file is not part of this job")
        if record.state is not FileState.SUCCEEDED:
            raise HTTPException(
                status_code=409,
                detail=f"file is {record.state.value}"
                + (f" ({record.reason.value})" if record.reason else ""),
            )

        directory = services.storage.out_dir(file_sha256)
        suffix = ".metadata.json" if sidecar else ".md"
        matches = sorted(directory.glob(f"*{suffix}"))
        if not matches:
            raise HTTPException(
                status_code=404,
                detail="no sidecar was written for this file" if sidecar else "no output",
            )
        return FileResponse(
            matches[0],
            media_type="application/json" if sidecar else "text/markdown; charset=utf-8",
            filename=matches[0].name,
        )

    # WP12's UI, mounted on the same app so it shares one orchestrator and one queue.
    # Imported here rather than at module scope because the UI imports `Deps` from this
    # module, and a top-level import would be circular.
    from pdfepub2md.ui import router as ui_router

    app.include_router(ui_router)

    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        """The UI is the product surface, and `/` is where people look for it.

        Kept out of the OpenAPI document: this is a convenience for whoever typed the host
        into a browser, not part of the API surface INTERFACES.md pins.
        """
        return RedirectResponse(ui_router.prefix)

    @app.get("/health")
    async def health(services: Deps):  # type: ignore[no-untyped-def]
        return {"status": "ok", "queue_depth": services.queue.depth()}

    return app


def _load(services: Services, job_id: UUID) -> JobManifest:
    try:
        return services.store.load(job_id)
    except JobNotFound as error:
        raise HTTPException(status_code=404, detail=f"no such job {job_id}") from error


def _json(manifest: JobManifest, status: int = 200) -> JSONResponse:
    """Serialise through the model, so the response is the INTERFACES.md §1 payload.

    Hand-building a dict here would let the API and the schema drift, which is the whole
    thing the committed JSON Schemas exist to prevent.
    """
    return JSONResponse(manifest.model_dump(mode="json", exclude_none=True), status_code=status)


#: Importable for ``uvicorn pdfepub2md.api.app:app``.
app = create_app()


__all__ = ["ReasonCode", "Services", "app", "create_app"]
