"""The routing lexicon: the vendored asset, and rule 3 on a true positive (RISKS.md R8).

Before R8, rule 3 had never fired on a real mis-decoded text layer, because the signal it
consumed could not distinguish one from ordinary prose. These tests exist so that cannot
silently become true again.
"""

from __future__ import annotations

import re
import string
from importlib.resources import files
from pathlib import Path

import pytest

from pdfepub2md.pdf import Lexicon, default_lexicon, inventory_for_path, lexicon_hit_rate
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.pdf.route import DEFAULT_THRESHOLDS
from pdfepub2md.pdf.signals import DEFAULT_WORDLIST, WORDLIST_PACKAGE
from pdfepub2md.schemas import RouteChoice
from tests.fixtures.gen.pdfs import f01_born_digital, f10b_mis_decoded_text_layer, mis_map
from tests.framework_docs import read

# --- the vendored asset ---------------------------------------------------------------


def test_the_wordlist_ships_with_the_package() -> None:
    assert default_lexicon().wordlist


def test_the_licence_notice_ships_beside_it() -> None:
    """SCOWL's UKACD component requires its notice be reproduced verbatim, so shipping the
    word data without the notice would breach the terms the asset arrived under."""
    notice = files(WORDLIST_PACKAGE).joinpath("en.COPYRIGHT").read_text(encoding="utf-8")
    assert "UK Advanced Cryptics Dictionary" in notice
    assert "Kevin Atkinson" in notice


def test_every_entry_can_actually_match_a_token() -> None:
    """Entries the tokeniser could never produce — possessives, initialisms with periods,
    two-letter words — would inflate the asset without ever being looked up."""
    entry = re.compile(r"^[^\W\d_]{3,}$")
    offenders = [word for word in default_lexicon().wordlist if not entry.match(word)]
    assert offenders == []


def test_the_wordlist_is_lowercased() -> None:
    """The tokeniser lowercases before lookup, so a capitalised entry is unreachable."""
    assert not [word for word in default_lexicon().wordlist if word != word.lower()]


def test_the_lexicon_is_read_once() -> None:
    """~89,000 entries per document would make the vocabulary the dominant cost of
    converting a short PDF."""
    assert default_lexicon() is default_lexicon()


def test_accented_loanwords_survived_the_encoding() -> None:
    """SCOWL's word lists are ISO-8859-1. Decoding them as UTF-8 would replace every
    accented character, making those entries permanently unmatchable."""
    lexicon = default_lexicon()
    assert lexicon.is_word("café") or lexicon.is_word("abbé")


# --- separation: the property the whole change turns on -------------------------------


def framework_pages() -> list[str]:
    """Real English prose, independent of SCOWL: the framework documents themselves."""
    sources = ("ARCHITECTURE.md", "PIPELINE.md", "OUTPUT_CONTRACT.md")
    prose = "\n".join(read(name) for name in sources)
    prose = re.sub(r"```.*?```", " ", prose, flags=re.S)
    prose = re.sub(r"[|`#*\-_>]", " ", prose)
    prose = re.sub(r"\s+", " ", prose).strip()
    return [prose[index : index + 2000] for index in range(0, len(prose), 2000)]


def test_real_english_clears_the_threshold_everywhere() -> None:
    lexicon = default_lexicon()
    rates = [lexicon_hit_rate(page, lexicon) for page in framework_pages()]
    assert min(rates) > DEFAULT_THRESHOLDS.min_lexicon_hit_rate


def test_mis_mapped_text_falls_far_below_the_threshold() -> None:
    lexicon = default_lexicon()
    rates = [lexicon_hit_rate(mis_map(page), lexicon) for page in framework_pages()]
    assert max(rates) < DEFAULT_THRESHOLDS.min_lexicon_hit_rate


def test_the_two_classes_do_not_overlap() -> None:
    """The calibration margin, asserted as a property rather than a recorded number.

    TEST_STRATEGY.md §3 keeps measured values in a baseline rather than in assertions;
    what belongs in a test is that separation exists at all, since a change that erodes it
    is the failure this guards against.
    """
    lexicon = default_lexicon()
    pages = framework_pages()
    real = min(lexicon_hit_rate(page, lexicon) for page in pages)
    mapped = max(lexicon_hit_rate(mis_map(page), lexicon) for page in pages)
    assert real > mapped


@pytest.mark.parametrize("shift", [1, 7, 13, 19])
def test_separation_holds_for_any_substitution(shift: int) -> None:
    """The specific permutation must not matter — a real broken map is arbitrary."""
    letters = string.ascii_lowercase
    table = str.maketrans(letters, letters[shift:] + letters[:shift])
    lexicon = default_lexicon()
    rates = [lexicon_hit_rate(page.lower().translate(table), lexicon) for page in framework_pages()]
    assert max(rates) < DEFAULT_THRESHOLDS.min_lexicon_hit_rate


# --- F10b end to end -------------------------------------------------------------------


def test_f10b_routes_to_ocr_by_rule_three(reader: PyMuPdfReader, tmp_path: Path) -> None:
    """TEST_STRATEGY.md F10b. Rule 2 cannot see this file — it contains no U+FFFD — so
    rule 3 is the only thing standing between a mis-decoded text layer and an output full
    of confident gibberish."""
    path = tmp_path / "mis-decoded.pdf"
    path.write_bytes(f10b_mis_decoded_text_layer().data)

    inventory = inventory_for_path(reader, path)
    for decision in inventory.routes:
        assert decision.route is RouteChoice.OCR
        assert decision.rule_fired == 3
        assert decision.signals.replacement_ratio == 0.0, "rule 2 must not be what caught it"


def test_f10b_reports_that_the_lexicon_did_not_cover_it(
    reader: PyMuPdfReader, tmp_path: Path
) -> None:
    """D3 forbids silent degradation, and routing an entire document off its text layer is
    degradation. RISKS.md R11: the same warning covers an unsupported language, because
    rule 3 cannot tell the two apart."""
    path = tmp_path / "mis-decoded.pdf"
    path.write_bytes(f10b_mis_decoded_text_layer().data)
    assert inventory_for_path(reader, path).warnings == ("lexicon_coverage_low",)


def test_a_clean_document_reports_no_warning(reader: PyMuPdfReader, tmp_path: Path) -> None:
    path = tmp_path / "clean.pdf"
    path.write_bytes(f01_born_digital().data)
    assert inventory_for_path(reader, path).warnings == ()


def test_a_supplied_wordlist_replaces_the_bundled_one(tmp_path: Path) -> None:
    """``--wordlist`` is how an operator serves a language or vocabulary the bundled list
    does not cover (RISKS.md R11)."""
    path = tmp_path / "words.txt"
    path.write_text("ledger\napparatus\n", encoding="utf-8")
    lexicon = Lexicon.from_wordlist_file(path)
    assert lexicon.wordlist == {"ledger", "apparatus"}
    assert not lexicon.is_word("the")


def test_the_bundled_wordlist_name_is_stable() -> None:
    """Renaming the asset would break the wheel's package data without failing a build."""
    assert DEFAULT_WORDLIST == "en.txt"
    assert files(WORDLIST_PACKAGE).joinpath(DEFAULT_WORDLIST).is_file()


# --- CLI wiring ------------------------------------------------------------------------


def test_cli_exposes_both_wordlist_controls() -> None:
    """``--wordlist PATH`` replaces the vocabulary; ``--no-wordlist`` disables rule 3.

    They are different intentions and must not collide into one option: an operator with a
    French document wants the first, and one who distrusts the rule entirely wants the
    second. Supplying an empty list is never the right way to express either.
    """
    from typer.testing import CliRunner

    from pdfepub2md.cli import app

    help_text = CliRunner().invoke(app, ["convert", "--help"]).output
    assert "--wordlist" in help_text
    assert "--no-wordlist" in help_text


def test_packaging_declares_the_wordlist_assets() -> None:
    """Dropping this configuration would ship a wheel with no vocabulary and, worse, no
    licence notice — SCOWL's UKACD component requires the notice travel with the data.
    A static check because a real wheel build is too slow for the unit suite; the wheel
    contents are verified by hand at release."""
    pyproject = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(
        encoding="utf-8"
    )
    assert "src/pdfepub2md/assets/wordlists/*" in pyproject
