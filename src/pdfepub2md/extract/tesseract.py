"""The Tesseract implementation of :class:`~pdfepub2md.extract.ocr.OcrEngine`.

**This is the only module permitted to invoke Tesseract**, for the same reason
``pymupdf_reader.py`` is the only one permitted to import PyMuPDF: the engine is an
external dependency with its own licence position (ARCHITECTURE.md §5 records the wrapper
as Apache 2.0 verified from package metadata, and the engine's own licence as
[unverified]), and confining it keeps a swap cheap.

Tesseract is invoked as a subprocess rather than through ``pytesseract``. The wrapper adds
a dependency to shell out to the same binary and return the same TSV, and the TSV is a
documented, stable format: a header row followed by one row per detected element, with a
``conf`` column carrying 0-100 for words and -1 for the structural rows. Parsing it
directly is fewer moving parts, and it keeps the fabrication-control inputs of D3 under our
own parser rather than a third party's.
"""

from __future__ import annotations

import csv
import io
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from pdfepub2md.extract.ocr import OcrResult, OcrWord
from pdfepub2md.pipeline import DeterministicError, TransientError

#: Tesseract's TSV columns. ``conf`` and ``text`` are the two this stage needs.
_CONF_COLUMN = "conf"
_TEXT_COLUMN = "text"

#: Seconds before a page's OCR is abandoned. Tesseract occasionally pathologises on noisy
#: input; without a bound one bad page could stall a worker until its heartbeat lapses
#: (ARCHITECTURE.md §9), which would look like a lost worker rather than a slow page.
DEFAULT_TIMEOUT = 120


#: Well-known install locations, consulted when the binary is not on PATH.
#:
#: The Windows installer does not add Tesseract to PATH, so a correctly installed engine is
#: invisible to ``shutil.which`` until the user edits their environment. Looking in the
#: standard location is the difference between "it works" and "it works after you read the
#: docs", and the paths are specific enough that finding one is unambiguous.
_WELL_KNOWN = (
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    "/usr/local/bin/tesseract",
    "/opt/homebrew/bin/tesseract",
    "/usr/bin/tesseract",
)

#: Explicit override for a custom install, consulted before PATH.
ENGINE_ENV_VAR = "TESSERACT_CMD"

#: The name a caller means when it has expressed no preference.
DEFAULT_BINARY = "tesseract"


def find_tesseract(binary: str = DEFAULT_BINARY) -> str | None:
    """Locate the engine. Returns the command to invoke, or ``None``.

    Precedence runs most-specific-first, and the reason is that a *substitution* is worse
    than a failure. A caller who names a binary, or an operator who sets
    ``TESSERACT_CMD``, has made a choice; quietly running some other engine found elsewhere
    on the machine would produce results attributed to the wrong tool — and the sidecar
    would faithfully record the version of an engine nobody asked for.

    So the well-known-locations scan applies *only* to the default request. Naming a binary
    that does not exist is an error, not an invitation to look around.
    """
    if binary != DEFAULT_BINARY:
        return shutil.which(binary)

    override = os.environ.get(ENGINE_ENV_VAR)
    if override:
        return override

    found = shutil.which(binary)
    if found:
        return found

    return next((path for path in _WELL_KNOWN if Path(path).is_file()), None)


class TesseractUnavailable(RuntimeError):
    """The engine could not be located.

    Raised at construction rather than on first use, so a misconfigured deployment fails
    when it starts up rather than partway through someone's book.
    """


@dataclass
class TesseractEngine:
    """OcrEngine over the ``tesseract`` binary."""

    binary: str = DEFAULT_BINARY
    language: str = "eng"
    """Recognition language. English matches the routing lexicon's scope (RISKS.md R11);
    a document in another language needs both changed together, or OCR will read it with
    the wrong character model and routing will not recognise the result either way."""

    timeout: int = DEFAULT_TIMEOUT
    tool_version: str = field(default="", init=False)

    def __post_init__(self) -> None:
        resolved = find_tesseract(self.binary)
        if resolved is None:
            raise TesseractUnavailable(
                f"{self.binary!r} was not found on PATH or in the usual install "
                f"locations. Install Tesseract 5.3+ (ARCHITECTURE.md §5), or set "
                f"{ENGINE_ENV_VAR} to its full path."
            )
        # Resolved once, at construction. Re-resolving per page would let the engine change
        # underneath a job, and TEST_STRATEGY.md §4 makes a version change a recalibration
        # trigger — so the version recorded in the sidecar must be the one that ran.
        self.binary = resolved
        self.tool_version = f"tesseract {self.version()}"

    def version(self) -> str:
        """The engine version, for ``tool_versions.tesseract`` in the sidecar.

        TEST_STRATEGY.md §4 makes a Tesseract version change a recalibration trigger, so
        this has to be the real reported version rather than a configured constant.
        """
        try:
            completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
                [self.binary, "--version"],
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise TesseractUnavailable(f"cannot run {self.binary}: {error}") from error

        first = (completed.stdout or completed.stderr).splitlines()[:1]
        if not first:
            return "unknown"
        # "tesseract 5.3.4" and "tesseract v5.5.3.20260724" both appear in the wild; the
        # sidecar wants the bare version, so the marker prefix goes.
        parts = first[0].split()
        return parts[1].lstrip("v") if len(parts) > 1 else "unknown"

    def recognise(self, image: bytes) -> OcrResult:
        """Run Tesseract over a rendered page and parse its TSV.

        A crash or timeout is ``transient`` per PIPELINE.md §5 — the engine is a
        subprocess and subprocesses fail for reasons that do not recur. Output that cannot
        be parsed is ``deterministic``: the same bytes will not parse differently next time.
        """
        try:
            completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
                [self.binary, "stdin", "stdout", "-l", self.language, "tsv"],
                input=image,
                capture_output=True,
                timeout=self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise TransientError(f"tesseract timed out after {self.timeout}s") from error
        except OSError as error:
            raise TransientError(f"tesseract failed to run: {error}") from error

        if completed.returncode != 0:
            detail = completed.stderr.decode("utf-8", errors="replace").strip()
            raise TransientError(f"tesseract exited {completed.returncode}: {detail}")

        return parse_tsv(completed.stdout.decode("utf-8", errors="replace"))


def parse_tsv(tsv: str) -> OcrResult:
    """Parse Tesseract's TSV into words.

    Rows with confidence -1 are structural (page, block, paragraph, line) and carry no
    word; they are dropped here so the arithmetic in :mod:`pdfepub2md.extract.ocr` never
    sees them. Blank ``text`` values are dropped for the same reason — Tesseract emits a
    row per detected element, not per word it actually read.
    """
    reader = csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE)
    if reader.fieldnames is None or _CONF_COLUMN not in reader.fieldnames:
        raise DeterministicError(
            "tesseract output is not the expected TSV", reason="text_extract_error"
        )

    words: list[OcrWord] = []
    for row in reader:
        raw = (row.get(_TEXT_COLUMN) or "").strip()
        if not raw:
            continue
        try:
            confidence = float(row.get(_CONF_COLUMN) or -1)
        except ValueError:
            continue
        if confidence < 0:
            continue
        words.append(OcrWord(text=raw, confidence=confidence))

    return OcrResult(words=tuple(words))


def available(binary: str = DEFAULT_BINARY) -> bool:
    """Whether the engine can be constructed. Used to skip integration tests."""
    return find_tesseract(binary) is not None
