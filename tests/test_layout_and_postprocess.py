"""F02 and F05: multi-column reading order, running heads and de-hyphenation.

These cover the two contract rules that carry the strongest justifications in the
document — §10 calls interleaved column text "the single most damaging extraction defect
for model consumption because it corrupts sentences, not merely structure", and §8 removes
furniture that is "pure token waste" and "pollutes retrieval".
"""

from __future__ import annotations

from pathlib import Path

from pdfepub2md.assemble.postprocess import (
    build_vocabulary,
    dehyphenate,
    find_furniture,
    normalise,
    strip_furniture,
)
from pdfepub2md.contract import check_document
from pdfepub2md.convert import convert_pdf
from pdfepub2md.extract.text_layer import SOFT_HYPHEN
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.store import Storage
from tests.fixtures.gen.pdfs import (
    F02_LEFT,
    F02_RIGHT,
    F05_COMPOUND,
    F05_JOINED,
    F05_RUNNING_HEAD,
    f02_two_column,
    f05_running_heads,
)


def convert(reader: PyMuPdfReader, storage: Storage, tmp_path: Path, fixture, name: str) -> str:
    path = tmp_path / name
    path.write_bytes(fixture.data)
    return convert_pdf(reader, storage, path).document.markdown


def body_lines(markdown: str) -> list[str]:
    body = markdown.split("---\n", 2)[2]
    return [line for line in body.split("\n") if line.strip() and not line.startswith("<!--")]


# --- F02: reading order -------------------------------------------------------------


def test_f02_reads_columns_in_order_with_zero_interleaving(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """F02's binary assertion: reading order equals the ground-truth sequence, and no
    ground-truth sentence is split across non-adjacent output positions."""
    markdown = convert(reader, storage, tmp_path, f02_two_column(), "two-column.pdf")
    body = " ".join(markdown.split())

    positions = []
    for paragraph in (*F02_LEFT, *F02_RIGHT):
        expected = " ".join(paragraph.split())
        assert expected in body, f"paragraph was split or reordered: {expected[:60]}..."
        positions.append(body.index(expected))

    assert positions == sorted(positions), "left column did not precede right column"


def test_f02_output_conforms(reader: PyMuPdfReader, storage: Storage, tmp_path: Path) -> None:
    markdown = convert(reader, storage, tmp_path, f02_two_column(), "two-column.pdf")
    assert check_document(markdown) == []


# --- F05: running heads, folios, de-hyphenation --------------------------------------


def test_f05_removes_every_running_head(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """F05: "Zero running-head lines in output"."""
    markdown = convert(reader, storage, tmp_path, f05_running_heads(), "running-heads.pdf")
    assert F05_RUNNING_HEAD not in markdown


def test_f05_removes_bare_folios(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """§8: the anchor of §7 replaces the folio's function."""
    markdown = convert(reader, storage, tmp_path, f05_running_heads(), "running-heads.pdf")
    assert not any(line.strip().isdigit() for line in body_lines(markdown))


def test_f05_joins_attested_hyphenations(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """"All dictionary-verifiable hyphenations joined".

    De-hyphenation keeps both of §8's grounds — the joined form is attested by the
    document *or* by the reference wordlist — which is exactly the union routing had to
    give up (RISKS.md R8). The rules diverge on purpose: here the question is whether one
    joined form is a real word, and the document is sound evidence about its own
    vocabulary.
    """
    markdown = convert(reader, storage, tmp_path, f05_running_heads(), "running-heads.pdf")
    assert F05_JOINED in markdown
    assert "ten-sion" not in markdown
    assert SOFT_HYPHEN not in markdown


def test_f05_preserves_unattested_hyphenations(
    reader: PyMuPdfReader, storage: Storage, tmp_path: Path
) -> None:
    """"Non-word hyphenations preserved". Joining an unattested compound would invent a
    word, which §8's conservatism exists to prevent."""
    markdown = convert(reader, storage, tmp_path, f05_running_heads(), "running-heads.pdf")
    assert F05_COMPOUND in markdown


def test_f05_output_conforms(reader: PyMuPdfReader, storage: Storage, tmp_path: Path) -> None:
    markdown = convert(reader, storage, tmp_path, f05_running_heads(), "running-heads.pdf")
    assert check_document(markdown) == []


# --- post-processing units -----------------------------------------------------------


def test_normalise_collapses_digits_so_folios_match_across_pages() -> None:
    """§8's normalised form is what lets page 14's and page 15's headers be recognised as
    the same running head."""
    assert normalise("14   THE MEASUREMENT PROBLEM") == normalise("15   THE MEASUREMENT PROBLEM")
    assert normalise("14 THE PROBLEM") == "# THE PROBLEM"


def test_furniture_needs_both_the_fraction_and_the_minimum_count() -> None:
    """§8 requires "at least 40 per cent of pages, minimum 3 occurrences"."""
    two_of_two = [["HEAD", "body"], ["HEAD", "body"]]
    assert find_furniture(two_of_two).heads == frozenset()

    three_of_three = [["HEAD", "body"]] * 3
    assert find_furniture(three_of_three).heads == frozenset({"HEAD"})


def test_furniture_is_position_sensitive() -> None:
    """A phrase heading one page and footing another is not furniture; counting the two
    together would delete real text."""
    pages = [["PHRASE", "body"], ["body", "PHRASE"], ["PHRASE", "body"], ["body", "PHRASE"]]
    furniture = find_furniture(pages)
    assert furniture.heads == frozenset()
    assert furniture.feet == frozenset()


def test_headings_are_never_stripped_as_furniture() -> None:
    """A repeated heading is content. Removing it would break the §2 hierarchy.

    Each page carries genuinely distinct body text — distinct in words, not merely in a
    number, since §8 collapses digits before comparing and "body of page 1" and "body of
    page 2" normalise to the same line.
    """
    bodies = ["alpha text", "beta text", "gamma text", "delta text"]
    pages = [["## Chapter", body] for body in bodies]
    furniture = find_furniture(pages)
    assert furniture.heads == frozenset({"## Chapter"})
    assert strip_furniture(pages[0], furniture) == ["## Chapter", "alpha text"]


def test_dehyphenate_joins_only_attested_forms() -> None:
    vocabulary = build_vocabulary(["the tension in the argument"])
    assert dehyphenate(f"ten{SOFT_HYPHEN}sion", vocabulary) == "tension"
    assert dehyphenate(f"quasi{SOFT_HYPHEN}classical", vocabulary) == "quasi-classical"


def test_split_words_cannot_vouch_for_their_own_joining() -> None:
    """The vocabulary is harvested with soft hyphens broken, so a word that only ever
    appears split is not evidence that the joined form is real."""
    vocabulary = build_vocabulary([f"ten{SOFT_HYPHEN}sion"])
    assert dehyphenate(f"ten{SOFT_HYPHEN}sion", vocabulary) == "ten-sion"


def test_a_reference_wordlist_also_authorises_joining() -> None:
    """§8's other ground: the joined word "appears in a reference wordlist"."""
    vocabulary = build_vocabulary([], wordlist=frozenset({"tension"}))
    assert dehyphenate(f"ten{SOFT_HYPHEN}sion", vocabulary) == "tension"
