"""Stage-output storage: the mechanism behind the idempotency contract (WP02).

PIPELINE.md preamble: "Every stage is idempotent by construction: its output is stored
under (file_sha256, page_number|item_id, stage_name, tool_version) and a stage finding
its key present returns the stored output."

That key has four parts, but ARCHITECTURE.md §7 fixes the path as
``/work/{file_sha}/pages/{n}/{stage}.json`` — with no room for the tool version. The two
statements are reconciled by storing ``tool_version`` *inside* the record and treating a
record written by a different version as a miss: a different tool version is a different
key, so it is not "its key present", and the stage recomputes and overwrites. This keeps
the documented layout byte for byte while giving the key its full four-part meaning, and
it gives the TEST_STRATEGY.md §4 recalibration trigger its teeth — a Tesseract or
PyMuPDF upgrade invalidates prior page work rather than silently reusing it.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pdfepub2md.store.atomic import replace_atomically
from pdfepub2md.store.layout import Storage

_TOOL_VERSION_FIELD = "_tool_version"
_PAYLOAD_FIELD = "payload"


@dataclass(frozen=True, slots=True)
class StageKey:
    """The four-part idempotency key.

    ``unit`` is a page number for PDFs, a spine item id for EPUBs, and ``None`` for
    whole-file stages such as Assemble.
    """

    file_sha256: str
    unit: int | str | None
    stage: str
    tool_version: str


class Workspace:
    """Reads and writes stage outputs under ``/work``."""

    def __init__(self, storage: Storage) -> None:
        self._storage = storage

    def path_for(self, key: StageKey) -> Path:
        if key.unit is None:
            directory = self._storage.file_work(key.file_sha256)
        elif isinstance(key.unit, int):
            directory = self._storage.page_dir(key.file_sha256, key.unit)
        else:
            directory = self._storage.item_dir(key.file_sha256, key.unit)
        return directory / f"{key.stage}.json"

    def load(self, key: StageKey) -> Any | None:
        """The stored payload, or ``None`` if this exact key has no output.

        A record from a different tool version, or one that fails to parse, is a miss:
        recomputing is always safe, whereas returning output from a version whose
        behaviour has since changed would corrupt provenance in the sidecar.
        """
        path = self.path_for(key)
        if not path.exists():
            return None
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None
        if not isinstance(record, dict) or record.get(_TOOL_VERSION_FIELD) != key.tool_version:
            return None
        return record.get(_PAYLOAD_FIELD)

    def store(self, key: StageKey, payload: Any) -> Path:
        """Write *payload* under *key*, atomically.

        At-least-once queue delivery (ARCHITECTURE.md §9) means two workers may run the
        same stage concurrently. Both compute the same value, so the last writer wins
        harmlessly — but only if no reader can observe a half-written file, hence the
        temp-and-rename.
        """
        path = self.path_for(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {_TOOL_VERSION_FIELD: key.tool_version, _PAYLOAD_FIELD: payload}
        _atomic_write_text(path, json.dumps(record, ensure_ascii=False, indent=2) + "\n")
        return path

    def render_path(self, file_sha256: str, page: int) -> Path:
        return self._storage.render(file_sha256, page)

    def store_render(self, file_sha256: str, page: int, image: bytes) -> Path:
        """Retain a rasterised page for possible vision escalation (PIPELINE.md §5)."""
        path = self.render_path(file_sha256, page)
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_bytes(path, image)
        return path


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    try:
        with os.fdopen(handle, "wb") as sink:
            sink.write(data)
        replace_atomically(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))
