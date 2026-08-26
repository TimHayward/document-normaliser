"""WP02 acceptance: identical content occupies one blob, stage outputs are retrievable
by their key tuple, and a tool-version change invalidates prior work.
"""

from __future__ import annotations

import hashlib
import io
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from pdfepub2md.store import (
    StageKey,
    Storage,
    Workspace,
    replace_atomically,
    write_blob,
)
from pdfepub2md.store.atomic import SHARING_ERRORS


@pytest.fixture
def storage(tmp_path: Path) -> Storage:
    return Storage(tmp_path).ensure()


# --- blobs --------------------------------------------------------------------------


def test_streamed_hash_equals_a_reference_hash(storage: Storage) -> None:
    """BUILD_PLAN.md WP02: "streamed hash equals a reference hash for a large file".

    Larger than one CHUNK_SIZE read so the incremental path is genuinely exercised.
    """
    payload = (b"the measurement problem" * 4096)[: 3 * 1024 * 1024]
    info = write_blob(storage, io.BytesIO(payload))
    assert info.sha256 == hashlib.sha256(payload).hexdigest()
    assert info.size_bytes == len(payload)
    assert info.path.read_bytes() == payload


def test_identical_content_uploaded_twice_occupies_one_blob(storage: Storage) -> None:
    payload = b"%PDF-1.7 identical bytes"
    first = write_blob(storage, io.BytesIO(payload))
    second = write_blob(storage, io.BytesIO(payload))

    assert first.sha256 == second.sha256
    assert first.deduplicated is False
    assert second.deduplicated is True
    assert [path.name for path in storage.blobs.iterdir()] == [first.sha256]


def test_blob_name_is_its_hash(storage: Storage) -> None:
    info = write_blob(storage, io.BytesIO(b"content"))
    assert info.path.name == info.sha256
    assert info.path.parent == storage.blobs


def test_a_failed_write_leaves_no_partial_blob(storage: Storage) -> None:
    """The destination name is the hash, so a partial file must never reach it."""

    class Exploding(io.BytesIO):
        def read(self, size: int = -1) -> bytes:
            raise OSError("disk went away")

    with pytest.raises(OSError):
        write_blob(storage, Exploding(b"never lands"))
    assert list(storage.blobs.iterdir()) == []


# --- stage outputs ------------------------------------------------------------------

SHA = "a" * 64


def test_stage_output_is_retrievable_by_its_key(storage: Storage) -> None:
    workspace = Workspace(storage)
    key = StageKey(SHA, 7, "text_extract", "pymupdf 1.28.2")
    assert workspace.load(key) is None

    workspace.store(key, {"markdown_fragment": "some text"})
    assert workspace.load(key) == {"markdown_fragment": "some text"}


def test_stage_outputs_are_keyed_apart_by_unit_and_stage(storage: Storage) -> None:
    workspace = Workspace(storage)
    workspace.store(StageKey(SHA, 1, "text_extract", "v1"), "page one")
    workspace.store(StageKey(SHA, 2, "text_extract", "v1"), "page two")
    workspace.store(StageKey(SHA, 1, "route", "v1"), "route one")

    assert workspace.load(StageKey(SHA, 1, "text_extract", "v1")) == "page one"
    assert workspace.load(StageKey(SHA, 2, "text_extract", "v1")) == "page two"
    assert workspace.load(StageKey(SHA, 1, "route", "v1")) == "route one"


def test_a_different_tool_version_is_a_miss(storage: Storage) -> None:
    """The key includes tool_version (PIPELINE.md preamble), so an upgraded extractor
    must recompute rather than inherit the old version's output. TEST_STRATEGY.md §4
    makes this the recalibration trigger."""
    workspace = Workspace(storage)
    workspace.store(StageKey(SHA, 3, "ocr", "tesseract 5.3.4"), {"page_conf": 91.0})

    assert workspace.load(StageKey(SHA, 3, "ocr", "tesseract 5.4.0")) is None
    assert workspace.load(StageKey(SHA, 3, "ocr", "tesseract 5.3.4")) == {"page_conf": 91.0}


def test_stage_output_path_matches_the_documented_layout(storage: Storage) -> None:
    """ARCHITECTURE.md §7 fixes /work/{file_sha}/pages/{n}/{stage}.json exactly."""
    workspace = Workspace(storage)
    path = workspace.path_for(StageKey(SHA, 14, "text_extract", "v1"))
    assert path == storage.root / "work" / SHA / "pages" / "14" / "text_extract.json"


def test_whole_file_stages_key_without_a_unit(storage: Storage) -> None:
    workspace = Workspace(storage)
    key = StageKey(SHA, None, "assemble", "v1")
    workspace.store(key, {"markdown": "..."})
    assert workspace.path_for(key) == storage.root / "work" / SHA / "assemble.json"
    assert workspace.load(key) == {"markdown": "..."}


def test_epub_items_get_their_own_workspace(storage: Storage) -> None:
    workspace = Workspace(storage)
    key = StageKey(SHA, "ch03", "epub_convert", "bs4 4.14")
    workspace.store(key, {"href": "ch03.xhtml"})
    assert workspace.load(key) == {"href": "ch03.xhtml"}


def test_item_ids_cannot_escape_the_workspace(storage: Storage) -> None:
    """Item ids come from a user-supplied OPF; a traversal attempt must stay contained."""
    workspace = Workspace(storage)
    path = workspace.path_for(StageKey(SHA, "../../etc/passwd", "epub_convert", "v1"))
    assert storage.file_work(SHA) in path.parents


def test_corrupt_stage_record_is_treated_as_a_miss(storage: Storage) -> None:
    """Recomputing is always safe; trusting an unparseable record is not."""
    workspace = Workspace(storage)
    key = StageKey(SHA, 1, "route", "v1")
    path = workspace.path_for(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ truncated", encoding="utf-8")
    assert workspace.load(key) is None


def test_render_is_retained_where_the_layout_says(storage: Storage) -> None:
    workspace = Workspace(storage)
    path = workspace.store_render(SHA, 31, b"\x89PNG\r\n\x1a\n")
    assert path == storage.root / "work" / SHA / "pages" / "31" / "render.png"
    assert path.read_bytes().startswith(b"\x89PNG")


# --- atomic replacement under a concurrent reader (Windows sharing) --------------------


def test_a_reader_holding_the_destination_open_does_not_lose_the_write(
    storage: Storage, tmp_path: Path
) -> None:
    """A rename onto a file another handle has open fails on Windows with WinError 5 or 32.

    Found in production code, not in a test: ``JobStore._write`` raised ``PermissionError``
    out of ``POST /jobs`` in roughly one full test run in four. The orchestrator is the sole
    writer of job state, so a lost rename is a state transition that silently did not happen
    — and the UI polls ``manifest.json`` continuously, which is exactly what holds the
    handle. Antivirus and search indexers do the same to any newly created file, which is
    why it reproduced on an idle machine.

    Here the interference is made deliberate and timed rather than waited for.
    """
    destination = tmp_path / "manifest.json"
    destination.write_text("old", encoding="utf-8")
    temp = tmp_path / ".manifest-new"
    temp.write_text("new", encoding="utf-8")

    reader = destination.open("r", encoding="utf-8")
    closed = threading.Event()

    def release() -> None:
        time.sleep(0.05)
        reader.close()
        closed.set()

    releaser = threading.Thread(target=release)
    releaser.start()
    try:
        replace_atomically(temp, destination)
    finally:
        releaser.join()
        if not closed.is_set():
            reader.close()

    assert destination.read_text(encoding="utf-8") == "new"
    assert not temp.exists()


def denying(winerror: int | None, failures: int) -> Callable[[object, object], None]:
    """An ``os.replace`` that refuses *failures* times, then succeeds."""
    remaining = [failures]

    def replace(temp: object, destination: object) -> None:
        if remaining[0] > 0:
            remaining[0] -= 1
            error = PermissionError("denied")
            if winerror is not None:
                error.winerror = winerror  # type: ignore[attr-defined]
            raise error

    replace.remaining = remaining  # type: ignore[attr-defined]
    return replace


@pytest.mark.parametrize("winerror", sorted(SHARING_ERRORS))
def test_a_sharing_violation_is_retried_until_it_clears(
    monkeypatch: pytest.MonkeyPatch, winerror: int
) -> None:
    """Both codes mean the same thing here: someone else has the file open. 5 is
    ERROR_ACCESS_DENIED, 32 is ERROR_SHARING_VIOLATION."""
    replace = denying(winerror, failures=3)
    monkeypatch.setattr("pdfepub2md.store.atomic.os.replace", replace)

    replace_atomically(Path("temp"), Path("destination"), pause=0.0)
    assert replace.remaining == [0], "gave up before the handle was released"


def test_a_permission_error_that_is_not_a_sharing_violation_is_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retrying a genuine ACL failure would turn a clear error into a slow one. Every
    ``PermissionError`` on POSIX lands here, since none of them carry a Windows code."""
    replace = denying(None, failures=99)
    monkeypatch.setattr("pdfepub2md.store.atomic.os.replace", replace)

    with pytest.raises(PermissionError):
        replace_atomically(Path("temp"), Path("destination"), pause=0.0)
    assert replace.remaining == [98], "an ACL failure was retried"


def test_a_handle_that_is_never_released_still_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """The retry is bounded. A file held open indefinitely is a real failure and must
    surface as one rather than hanging the sole writer of job state."""
    replace = denying(32, failures=99)
    monkeypatch.setattr("pdfepub2md.store.atomic.os.replace", replace)

    with pytest.raises(PermissionError):
        replace_atomically(Path("temp"), Path("destination"), attempts=4, pause=0.0)
    assert replace.remaining == [95], "did not use exactly the attempts it was given"
