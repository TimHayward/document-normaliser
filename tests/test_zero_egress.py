"""Zero egress, asserted rather than assumed (TEST_STRATEGY.md §2).

§2 requires that ``allow_vision: false`` runs make no network call, "asserted by a
network-capture shim in the test harness". This is that shim, plus the assertions that use
it.

The shim blocks at ``socket.socket.connect``, which is the narrowest point every outbound
TCP connection passes through regardless of which HTTP library sits above it. Patching an
SDK method would only prove that *one* path stayed quiet.

ARCHITECTURE.md §8 makes this the property the whole zero-egress mode rests on: the user is
told that with the flag off, their content does not leave the host. A claim like that is
worth testing at the socket.
"""

from __future__ import annotations

import socket
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from pdfepub2md.convert import convert_epub_file, convert_pdf
from pdfepub2md.extract.ocr import OcrResult, OcrWord
from pdfepub2md.extract.vision import CassetteClient, VisionResponse, extract, vision_disabled
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.schemas import JobFlags, PageStatus, ReasonCode
from pdfepub2md.store import Storage
from tests.fixtures.gen.epubs import f11_standard_epub3


class NetworkUsed(AssertionError):
    """Raised the moment anything opens a socket."""


@contextmanager
def no_network() -> Iterator[list[tuple]]:
    """Fail on any outbound connection attempt.

    Blocks at ``socket.connect`` rather than at an SDK boundary: that is the one chokepoint
    every HTTP client shares, so a pass here means nothing reached the network by *any*
    route, including one added later by a dependency.
    """
    attempts: list[tuple] = []
    original = socket.socket.connect

    def refuse(self: socket.socket, address: tuple) -> None:  # noqa: ANN401
        attempts.append(address)
        raise NetworkUsed(f"outbound connection attempted to {address!r}")

    socket.socket.connect = refuse  # type: ignore[method-assign]
    try:
        yield attempts
    finally:
        socket.socket.connect = original  # type: ignore[method-assign]


def test_the_shim_catches_a_real_connection() -> None:
    """Guards the guard. A shim that silently failed to intercept would make every test
    below pass for the wrong reason."""
    with no_network(), pytest.raises(NetworkUsed):
        socket.create_connection(("example.com", 80), timeout=1)


# --- the pipeline itself --------------------------------------------------------------


def test_converting_a_pdf_makes_no_network_call(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    with no_network():
        result = convert_pdf(reader, storage, f01_path, flags=JobFlags(sidecar="always"))
    assert result.output_path.exists()


def test_the_local_token_counter_makes_no_network_call(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    """PIPELINE.md §10 uses the local method when vision egress is not permitted. A job the
    user set to zero egress must not phone home merely to count its own output."""
    with no_network():
        result = convert_pdf(reader, storage, f01_path, flags=JobFlags(sidecar="always"))
    assert result.sidecar is not None
    assert result.sidecar.token_count_method == "bytes/4"


def test_converting_an_epub_makes_no_network_call(
    storage: Storage, tmp_path: Path
) -> None:
    """ARCHITECTURE.md §8: "EPUB content never leaves the system". There is no vision path
    for EPUB, so this is structural rather than a setting — and worth pinning as such."""
    path = tmp_path / "book.epub"
    path.write_bytes(f11_standard_epub3().data)
    with no_network():
        result = convert_epub_file(storage, path)
    assert result.output_path.exists()


def test_the_bundled_wordlist_is_local(
    reader: PyMuPdfReader, storage: Storage, f01_path: Path
) -> None:
    """Routing consults an 89,000-word vocabulary on every document; it is vendored
    precisely so that costs nothing and reaches nowhere (RISKS.md R8)."""
    with no_network():
        convert_pdf(reader, storage, f01_path)


# --- the vision path ------------------------------------------------------------------


def test_vision_disabled_makes_no_network_call() -> None:
    """§2's named case: ``allow_vision: false`` on an escalating page."""
    with no_network():
        result = vision_disabled(31, 30.0)
    assert result.status is PageStatus.FAILED
    assert result.failure_reason is ReasonCode.VISION_DISABLED


def test_cassette_replay_makes_no_network_call(tmp_path: Path) -> None:
    """Every vision test in the suite runs through this path, which is what lets the whole
    suite be offline by construction rather than by discipline."""
    image = b"\x89PNG\r\n\x1a\npage"
    client = CassetteClient(directory=tmp_path)
    client.save(image, VisionResponse(text="The ledger entry.", model="claude-opus-5"))

    ocr = OcrResult(
        words=(OcrWord(text="The", confidence=40.0), OcrWord(text="ledger", confidence=40.0))
    )
    with no_network():
        outcome = extract(31, image, ocr, 35.0, client)
    assert outcome.result.markdown_fragment == "The ledger entry."


def test_the_whole_suite_never_constructs_a_live_client() -> None:
    """The real client is only reachable through an explicit construction that no test
    performs. Asserted by grep rather than by trust, because the guarantee is about what
    the suite *cannot* do, not what it happens not to do today."""
    here = Path(__file__).resolve()
    # Built rather than written literally, so this file does not match its own scan.
    needle = "AnthropicVisionClient" + "("
    offenders = [
        path.name
        for path in here.parent.rglob("test_*.py")
        if path != here and needle in path.read_text(encoding="utf-8")
    ]
    assert offenders == [], f"a test constructs the live vision client: {offenders}"
