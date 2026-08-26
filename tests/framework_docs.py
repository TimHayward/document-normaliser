"""Helpers for reading the framework documents inside tests.

The framework set is the specification. Tests that need an example pull it out of the
document at run time rather than copying it into the test file, so a document edit that
invalidates a test surfaces as a failure instead of drifting quietly out of sync.
"""

from __future__ import annotations

import re
from pathlib import Path

FRAMEWORK = Path(__file__).resolve().parents[1] / "docs" / "framework"

_SECTION_RE = r"^##\s+{heading}.*?(?=^##\s|\Z)"


def read(name: str) -> str:
    return (FRAMEWORK / name).read_text(encoding="utf-8")


def section(name: str, heading: str) -> str:
    """The text of one ``##`` section, heading line included.

    *heading* is matched as a regex against the text after ``## ``.
    """
    pattern = re.compile(_SECTION_RE.format(heading=heading), re.M | re.S)
    match = pattern.search(read(name))
    if match is None:
        raise AssertionError(f"{name} has no section matching {heading!r}")
    return match.group(0)


def fenced_blocks(text: str, language: str | None = None) -> list[str]:
    """Contents of every fenced code block in *text*, optionally filtered by language."""
    blocks = re.findall(r"^```([a-z]*)\n(.*?)\n```", text, re.M | re.S)
    return [body for lang, body in blocks if language is None or lang == language]
