"""RISKS.md R1: PyMuPDF must be reachable through exactly one module.

The ruff ``banned-api`` rule in pyproject.toml is the primary enforcement. This is the
backstop, because the ruff rule can be silenced with a ``noqa`` and this cannot: the
value of the seam is entirely in it being airtight, and R1 blocks public deployment until
the licence position is settled, so the swap has to stay a one-file change.
"""

from __future__ import annotations

import re
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "src"
PERMITTED = SOURCE / "pdfepub2md" / "pdf" / "pymupdf_reader.py"

_IMPORT_RE = re.compile(r"^\s*(?:import|from)\s+(fitz|pymupdf)\b", re.M)


def test_only_the_reader_module_imports_pymupdf() -> None:
    offenders = [
        path.relative_to(SOURCE).as_posix()
        for path in SOURCE.rglob("*.py")
        if path != PERMITTED and _IMPORT_RE.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == [], (
        "PyMuPDF may only be imported in pdf/pymupdf_reader.py (INTERFACES.md §7, "
        f"RISKS.md R1); found imports in {offenders}"
    )


def test_the_permitted_module_actually_imports_it() -> None:
    """Guards against the test above passing because the seam moved and nobody noticed."""
    assert _IMPORT_RE.search(PERMITTED.read_text(encoding="utf-8"))
