"""Command line entry point.

The four flags map one-to-one onto :class:`~pdfepub2md.schemas.JobFlags`, so the CLI
exercises the same manifest the Upload API will build in WP03 rather than a parallel set
of options that could drift from it.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Annotated

import typer

from pdfepub2md import APPLICATION
from pdfepub2md.contract import check_document
from pdfepub2md.convert import UnsupportedRoute, convert_file
from pdfepub2md.epub import ArchiveBomb, DrmProtected, EpubParseError
from pdfepub2md.extract.tesseract import TesseractEngine, available
from pdfepub2md.extract.vision import DEFAULT_VISION_MODEL, AnthropicVisionClient
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.pdf.route import DEFAULT_THRESHOLDS
from pdfepub2md.pdf.signals import Lexicon, default_lexicon
from pdfepub2md.schemas import JobFlags
from pdfepub2md.store import Storage

app = typer.Typer(help=APPLICATION, add_completion=False, no_args_is_help=True)


@app.callback()
def main() -> None:
    """Keeps ``convert`` addressable as a subcommand.

    Typer collapses a single-command app into a bare invocation. Naming the subcommand
    now means ``pdfepub2md convert …`` keeps working unchanged when WP03 and WP12 add
    ``serve`` alongside it.
    """


@app.command()
def convert(
    source: Annotated[
        Path,
        typer.Argument(help="PDF or EPUB to convert.", exists=True, dir_okay=False),
    ],
    data_dir: Annotated[
        Path,
        typer.Option(
            "--data-dir",
            "-d",
            help="Storage root. Holds blobs/, work/ and out/ per ARCHITECTURE.md §7.",
        ),
    ] = Path("data"),
    password: Annotated[str | None, typer.Option(help="Password for an encrypted PDF.")] = None,
    allow_vision: Annotated[
        bool, typer.Option("--allow-vision/--no-vision", help="Permit the vision path.")
    ] = True,
    strict: Annotated[
        bool, typer.Option(help="Fail suspect pages instead of flagging them.")
    ] = False,
    double_pass: Annotated[bool, typer.Option(help="Second independent vision pass.")] = False,
    sidecar: Annotated[str, typer.Option(help="always or auto.")] = "auto",
    wordlist: Annotated[
        Path | None,
        typer.Option(
            "--wordlist",
            help="Replace the bundled English wordlist. One word per line.",
        ),
    ] = None,
    no_wordlist: Annotated[
        bool,
        typer.Option(
            "--no-wordlist",
            help="Disable routing rule 3, which detects a mis-decoded text layer.",
        ),
    ] = False,
    vision_model: Annotated[
        str,
        typer.Option(
            "--vision-model",
            help=(
                "Model id for the vision path. Via a router this is that router's id form, "
                "e.g. ~anthropic/claude-opus-latest. The endpoint itself comes from "
                "ANTHROPIC_BASE_URL (ARCHITECTURE.md §8)."
            ),
        ),
    ] = DEFAULT_VISION_MODEL,
) -> None:
    """Convert SOURCE (PDF or EPUB) to Markdown."""
    flags = JobFlags(
        allow_vision=allow_vision,
        strict=strict,
        double_pass=double_pass,
        sidecar=sidecar,  # type: ignore[arg-type]
    )
    storage = Storage(data_dir).ensure()

    # Turning rule 3 off means disabling the rule, not emptying the vocabulary: an empty
    # wordlist scores every page 0.0 and would route the whole document to OCR, which is
    # the most expensive possible reading of "no dictionary". See RISKS.md R8.
    thresholds = (
        replace(DEFAULT_THRESHOLDS, min_lexicon_hit_rate=None)
        if no_wordlist
        else DEFAULT_THRESHOLDS
    )
    lexicon = Lexicon.from_wordlist_file(wordlist) if wordlist else default_lexicon()

    # Constructed only when present and only when permitted. The vision client is built
    # solely if the job allows egress, so ARCHITECTURE.md §8's zero-egress mode cannot be
    # defeated by a client that merely happens to exist.
    engine = TesseractEngine() if available() else None
    vision = AnthropicVisionClient(model=vision_model) if allow_vision else None

    try:
        result = convert_file(
            PyMuPdfReader(),
            storage,
            source,
            flags=flags,
            password=password,
            lexicon=lexicon,
            thresholds=thresholds,
            ocr_engine=engine,
            vision_client=vision,
        )
    except UnsupportedRoute as error:
        # Warnings first: they usually explain the refusal that follows.
        _report(error.warnings)
        typer.secho(str(error), fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(code=2) from error
    except (DrmProtected, ArchiveBomb, EpubParseError) as error:
        # The EPUB refusals of PIPELINE.md §7 and ARCHITECTURE.md §8. Reported by their
        # reason code so the message matches what the sidecar will record.
        reason = {
            DrmProtected: "drm_protected",
            ArchiveBomb: "archive_bomb",
            EpubParseError: "epub_parse_error",
        }[type(error)]
        typer.secho(f"{reason}: {error}", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(code=2) from error

    _report(result.warnings)

    violations = check_document(result.document.markdown)
    for violation in violations:
        typer.secho(f"contract: {violation}", fg=typer.colors.RED, err=True)

    typer.echo(result.output_path)
    if result.sidecar_path is not None:
        typer.echo(result.sidecar_path)
    if violations:
        raise typer.Exit(code=1)


@app.command()
def serve(
    data_dir: Annotated[
        Path, typer.Option("--data-dir", "-d", help="Storage root, per ARCHITECTURE.md §7.")
    ] = Path("data"),
    host: Annotated[str, typer.Option(help="Bind address.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Bind port.")] = 8000,
    workers: Annotated[
        int, typer.Option(help="In-process file workers draining the queue.")
    ] = 1,
) -> None:
    """Run the API, the UI and the file workers together.

    One process by default, which is what the single-host stack is for. The workers run as
    background threads over the same SQLite queue the API writes to, so scaling out later
    means pointing a separate worker process at the same directory rather than rearchitecting
    anything — delivery is at-least-once either way.
    """
    import uvicorn

    from pdfepub2md.api import create_app

    application = create_app(data_dir)
    _start_workers(data_dir, workers)

    typer.secho(f"UI:  http://{host}:{port}/ui", fg=typer.colors.GREEN)
    typer.secho(f"API: http://{host}:{port}/docs", fg=typer.colors.GREEN)
    uvicorn.run(application, host=host, port=port, log_level="info")


def _start_workers(data_dir: Path, count: int) -> None:
    """Background workers plus the ARCHITECTURE.md §9 recovery sweep.

    The sweep matters as much as the workers: without something calling
    ``recover_lost_workers``, a file whose worker died would sit in PROCESSING forever and
    its job would never reach a terminal state.
    """
    import threading
    import time

    from pdfepub2md.extract.tesseract import TesseractEngine, available
    from pdfepub2md.extract.vision import AnthropicVisionClient
    from pdfepub2md.worker import build_worker

    engine = TesseractEngine() if available() else None
    if engine is None:
        typer.secho(
            "tesseract not found: scanned pages will fail (ARCHITECTURE.md §5)",
            fg=typer.colors.YELLOW,
            err=True,
        )

    def loop() -> None:
        worker = build_worker(data_dir, engine, AnthropicVisionClient())
        while True:
            if not worker.run_once():
                worker.orchestrator.recover_lost_workers()
                time.sleep(0.5)

    for _ in range(max(1, count)):
        threading.Thread(target=loop, daemon=True).start()


def _report(warnings: tuple[str, ...]) -> None:
    for warning in warnings:
        detail = WARNING_HELP.get(warning, "")
        typer.secho(f"warning: {warning} — {detail}", fg=typer.colors.YELLOW, err=True)


#: Public so diagnostics can explain a warning without restating it. Keyed by the codes
#: METADATA_SCHEMA.md §1 ``warnings`` carries.
WARNING_HELP = {
    "lexicon_coverage_low": (
        "no page matched the reference wordlist. The text layer is mis-decoded, or the "
        "document is not in English (RISKS.md R11). Every page will route to OCR."
    ),
    "notes_unresolved": (
        "at least one note reference could not be paired with a note body. The book is "
        "probably EPUB2, where PIPELINE.md §7's class heuristic is the only signal and "
        "its coverage is unverified. Those references stay as plain text."
    ),
}


if __name__ == "__main__":
    app()
