"""Shared fixtures.

The ``--live`` flag gates the only tests permitted to reach the network. Everything else
runs offline against recorded cassettes, which is what lets TEST_STRATEGY.md §2 assert
zero egress as a property of the suite rather than a hope.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.store import Storage
from tests.fixtures.gen.pdfs import PdfFixture, f01_born_digital, f18_blank_pages


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--live",
        action="store_true",
        default=False,
        help="Permit tests that call the Anthropic API. Requires ANTHROPIC_API_KEY.",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "live: needs real API access; skipped without --live")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--live"):
        return
    skip = pytest.mark.skip(reason="needs --live and ANTHROPIC_API_KEY")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def reader() -> PyMuPdfReader:
    return PyMuPdfReader()


@pytest.fixture
def storage(tmp_path: Path) -> Storage:
    return Storage(tmp_path / "data").ensure()


@pytest.fixture
def f01() -> PdfFixture:
    return f01_born_digital()


@pytest.fixture
def f18() -> PdfFixture:
    return f18_blank_pages()


@pytest.fixture
def f01_path(tmp_path: Path, f01: PdfFixture) -> Path:
    path = tmp_path / "measurement-problem.pdf"
    path.write_bytes(f01.data)
    return path
