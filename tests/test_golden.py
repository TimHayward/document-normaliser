"""TEST_STRATEGY.md §3 layer 1 — golden diff for the deterministic routes.

§3: "F01 to F05, F10b, F11, F12, F17 and F18 outputs are byte-golden after front matter
timestamp fields are excluded. Any diff fails CI."

These are the routes with no stochastic element: a born-digital text layer and an EPUB both
convert to exactly the same bytes every time, so any change at all is a change worth seeing.
The OCR fixtures cannot be treated this way and are not — §3's second layer covers F06 to
F09 with a metric envelope instead, in `test_baseline.py`.

Two fixtures §3's original list named are absent, and deliberately:

- **F10a** is not constructible against this reader (RISKS.md R14). Its rule-2 case is
  covered by a reader-level test instead.
- **F10b** has a garbage text layer and nothing else, so it converts to nothing without OCR
  — its output is a refusal, not a document. The spec-faithful version of it, laid over a
  scan so that "output derives from OCR" can be tested at all, is `f10b_mis_decoded_over_scan`
  and belongs with the OCR fixtures in layer 2.

Regenerate after a deliberate change, and read the diff before committing it:

    uv run python scripts/golden.py --update

The point of a golden file is not that it is correct — nothing here checks that — but that
changing it is a deliberate act that shows up in review. Correctness is what the contract
validator and the per-fixture assertions in the other modules are for.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pdfepub2md.contract import check_document
from pdfepub2md.convert import convert_file
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.store import Storage
from tests.fixtures.gen import epubs, pdfs

GOLDEN = Path(__file__).parent / "fixtures" / "golden"

#: The deterministic fixtures, with the extension each needs on disk — `convert_file`
#: sniffs the format from the bytes, but the fixtures are written out as real files so the
#: golden path exercises the same entry point the CLI and the worker use.
DETERMINISTIC = {
    "F01": (pdfs.f01_born_digital, ".pdf"),
    "F02": (pdfs.f02_two_column, ".pdf"),
    "F03": (pdfs.f03_table, ".pdf"),
    "F04": (pdfs.f04_headings, ".pdf"),
    "F05": (pdfs.f05_running_heads, ".pdf"),
    "F11": (epubs.f11_standard_epub3, ".epub"),
    "F12": (epubs.f12_epub_type_footnotes, ".epub"),
    "F17": (pdfs.f17_equation, ".pdf"),
    "F18": (pdfs.f18_blank_pages, ".pdf"),
}


def convert(identifier: str, tmp_path: Path) -> str:
    """Convert one fixture and return its Markdown."""
    generator, suffix = DETERMINISTIC[identifier]
    fixture = generator()
    tmp_path.mkdir(parents=True, exist_ok=True)
    source = tmp_path / f"{identifier}{suffix}"
    source.write_bytes(fixture.data)

    result = convert_file(
        PyMuPdfReader(), Storage(tmp_path / "data").ensure(), source, original_name=source.name
    )
    return result.document.markdown


@pytest.mark.parametrize("identifier", sorted(DETERMINISTIC))
def test_output_matches_its_golden(identifier: str, tmp_path: Path) -> None:
    """§3 layer 1. Any diff fails."""
    golden = GOLDEN / f"{identifier}.md"
    assert golden.exists(), (
        f"no golden for {identifier}; run `uv run python scripts/golden.py --update`"
    )

    produced = convert(identifier, tmp_path)
    expected = golden.read_text(encoding="utf-8")

    assert produced == expected, (
        f"{identifier} output changed. If the change is intended, run "
        f"`uv run python scripts/golden.py --update` and review the diff in the commit."
    )


@pytest.mark.parametrize("identifier", sorted(DETERMINISTIC))
def test_every_golden_conforms_to_the_output_contract(identifier: str) -> None:
    """A golden that violates the contract would freeze the violation in place, and every
    later change would be measured against it. Checked against the committed file rather
    than against a fresh conversion, so a stale golden is caught even if the code is fine."""
    violations = check_document((GOLDEN / f"{identifier}.md").read_text(encoding="utf-8"))
    assert violations == [], f"{identifier}: {violations}"


def test_the_golden_set_is_exactly_what_the_strategy_names() -> None:
    """§3 names the set. A fixture silently dropping out of it would remove its regression
    cover without removing the fixture, which is the failure this catches."""
    committed = {path.stem for path in GOLDEN.glob("*.md")}
    assert committed == set(DETERMINISTIC)


def test_conversion_is_reproducible_within_a_run(tmp_path: Path) -> None:
    """The premise of the whole layer. Front matter carries no timestamp — title, source,
    sha256, pages and generator are all functions of the input — so two conversions of one
    fixture are byte-identical, and a golden diff means something changed in the code."""
    first = convert("F01", tmp_path / "a")
    second = convert("F01", tmp_path / "b")
    assert first == second


def test_the_generator_version_is_the_one_thing_that_will_age_them() -> None:
    """Not a timestamp, but the one front-matter field that drifts without any behavioural
    change. It stays in the goldens deliberately: a version bump should require a conscious
    regeneration, and the regeneration is one command."""
    from pdfepub2md import APPLICATION  # noqa: PLC0415 - the point is the current value

    golden = (GOLDEN / "F01.md").read_text(encoding="utf-8")
    assert f'generator: "{APPLICATION}"' in golden


# --- the property the whole layer rests on --------------------------------------------


@pytest.mark.parametrize("identifier", sorted(DETERMINISTIC))
def test_the_fixture_itself_hashes_the_same_as_its_golden_records(identifier: str) -> None:
    """Fixture bytes must be reproducible, not merely their extracted text.

    The front matter carries `sha256` of the *source file*, so a fixture generator that
    embedded a timestamp or a random document id would make every golden fail on the second
    run — and would quietly invalidate the §3 baseline too, which compares metrics across
    runs and assumes the input is the same one.

    Three separate sources of drift had to be closed to get here, none of them visible in
    the extracted text: reportlab's per-save creation date and document id (fixed with
    `invariant=1`), zip member mtimes defaulting to "now" in the EPUB builder, and PyMuPDF's
    random trailer `/ID`, which it regenerates at save time and which was 59 bytes of a
    17 MB file.
    """
    import hashlib  # noqa: PLC0415 - only this test needs it

    generator, _ = DETERMINISTIC[identifier]
    digest = hashlib.sha256(generator().data).hexdigest()
    golden = (GOLDEN / f"{identifier}.md").read_text(encoding="utf-8")
    assert f'sha256: "{digest}"' in golden, (
        f"{identifier}'s bytes no longer hash to what its golden records; either the "
        f"fixture changed or its generator has stopped being deterministic"
    )
