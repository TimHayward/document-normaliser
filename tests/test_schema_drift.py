"""The committed JSON Schema files must match what the models export.

Independently implemented modules interoperate through the JSON Schemas, not through the
pydantic classes, so the exported files are the artefact that actually has to be right.
Regenerating them here and diffing turns "someone changed a model" into a reviewable
change to a committed contract rather than a silent change to the wire format.

To update after a deliberate model change:

    uv run python -m pdfepub2md.schemas.export
"""

from __future__ import annotations

import pytest

from pdfepub2md.schemas import CONTRACTS
from pdfepub2md.schemas.export import JSON_DIR, render


@pytest.mark.parametrize("name", sorted(CONTRACTS))
def test_committed_schema_matches_the_model(name: str) -> None:
    path = JSON_DIR / f"{name}.schema.json"
    assert path.exists(), f"{path.name} is not committed; run the export module"
    assert path.read_text(encoding="utf-8") == render(name), (
        f"{path.name} is stale. If the model change was intended, regenerate with "
        "'uv run python -m pdfepub2md.schemas.export' and commit the diff alongside "
        "the framework-document change that justifies it."
    )


def test_no_orphaned_schema_files() -> None:
    """A removed contract must not leave its schema behind for consumers to find."""
    on_disk = {path.stem.removesuffix(".schema") for path in JSON_DIR.glob("*.schema.json")}
    assert on_disk == set(CONTRACTS)
