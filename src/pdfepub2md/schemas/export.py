"""JSON Schema export for the INTERFACES.md contracts.

The exported files under ``schemas/json/`` are committed. ``tests/test_schema_drift.py``
regenerates them and fails if the tree differs, so a model edit that silently changes
the wire contract cannot pass CI: the diff has to be reviewed and committed alongside
whatever framework-document change justified it.

Draft 2020-12, matching the INTERFACES.md preamble.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pdfepub2md.schemas import CONTRACTS

JSON_DIR = Path(__file__).parent / "json"


def export(name: str) -> dict[str, Any]:
    """JSON Schema for one contract, with its INTERFACES.md ``$id`` attached."""
    model = CONTRACTS[name]
    schema = model.model_json_schema(mode="validation")
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": name, **schema}


def render(name: str) -> str:
    return json.dumps(export(name), indent=2, sort_keys=True) + "\n"


def write_all(directory: Path | None = None) -> list[Path]:
    """Write every contract schema. Returns the paths written, in export order."""
    target = directory or JSON_DIR
    target.mkdir(parents=True, exist_ok=True)
    written = []
    for name in sorted(CONTRACTS):
        path = target / f"{name}.schema.json"
        path.write_text(render(name), encoding="utf-8")
        written.append(path)
    return written


if __name__ == "__main__":
    for path in write_all():
        print(path)
