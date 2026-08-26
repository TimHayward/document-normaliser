"""Emit — PIPELINE.md §9.

Writes the assembled Markdown to ``/out/{file_sha}/{stem}.md``, where the stem is the
source filename stem "sanitised (NFC, path separators and control characters stripped,
collision suffix ``-2``, ``-3`` within the job)".

Storage errors are ``transient`` per §9, so they propagate for the retry policy to handle
rather than being swallowed here.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from pdfepub2md.assemble.postprocess import has_unresolved_hyphens
from pdfepub2md.schemas import AssembledDocument
from pdfepub2md.store.layout import Storage

STAGE_NAME = "emit"

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_SEPARATOR_RE = re.compile(r"[/\\]")

#: Reserved device names on Windows. A file called ``con.md`` cannot be created there, and
#: the upload filename is entirely user-controlled.
_RESERVED = {
    "con", "prn", "aux", "nul",
    *(f"com{digit}" for digit in range(1, 10)),
    *(f"lpt{digit}" for digit in range(1, 10)),
}


def sanitise_stem(filename: str, taken: set[str] | None = None) -> str:
    """Turn a source filename into a safe output stem, unique within *taken*.

    *taken* is mutated to record the returned stem, so a caller sanitising a whole bundle
    gets the ``-2``, ``-3`` collision suffixes §9 specifies without tracking them itself.
    """
    stem = Path(filename).stem
    stem = unicodedata.normalize("NFC", stem)
    stem = _SEPARATOR_RE.sub("-", stem)
    stem = _CONTROL_RE.sub("", stem)
    stem = stem.strip(" .")
    if not stem or stem.lower() in _RESERVED:
        stem = f"document-{stem}" if stem else "document"

    if taken is None:
        return stem

    candidate = stem
    suffix = 2
    while candidate.lower() in {existing.lower() for existing in taken}:
        candidate = f"{stem}-{suffix}"
        suffix += 1
    taken.add(candidate)
    return candidate


def render(document: AssembledDocument) -> bytes:
    """The exact bytes to write: UTF-8, LF line endings (§12).

    The soft hyphens Assemble introduced to carry wrap information must all have been
    resolved by de-hyphenation. One surviving here would ship an invisible character
    inside a word, which no consumer would see and every tokeniser would trip on — so it
    is a programming defect, raised rather than written out.
    """
    if has_unresolved_hyphens(document.markdown):
        raise ValueError("assembled document still contains unresolved soft hyphens")
    return document.markdown.replace("\r\n", "\n").encode("utf-8")


def emit(storage: Storage, file_sha256: str, stem: str, document: AssembledDocument) -> Path:
    """Write the document and return its path."""
    directory = storage.out_dir(file_sha256)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{stem}.md"
    path.write_bytes(render(document))
    return path
