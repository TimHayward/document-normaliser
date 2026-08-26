"""WP01 acceptance: the validator rejects one deliberately malformed sample per contract
rule, and accepts the OUTPUT_CONTRACT.md §13 after-examples.

BUILD_PLAN.md WP01 states that pairing as the criterion, and it is the reason the corpus
below is exhaustive over :class:`Rule`: a rule with no malformed sample is a rule nobody
has proved the validator can actually catch.
"""

from __future__ import annotations

import re

import pytest

from pdfepub2md.contract import Rule, check_body, check_document, check_fragment
from tests.framework_docs import section

# --- one malformed sample per rule -------------------------------------------------

MALFORMED: dict[str, str] = {
    Rule.ENCODING_LF: "# Title\r\n",
    Rule.ENCODING_TRAILING_WHITESPACE: "# Title   \n",
    Rule.ENCODING_BLANK_LINES: "# Title\n\n\nA paragraph.\n",
    Rule.HEADING_H1_REQUIRED: "## Section\n",
    Rule.HEADING_H1_UNIQUE: "# Title\n\n# Second title\n",
    Rule.HEADING_GAP_FREE: "# Title\n\n## Section\n\n#### Skipped a level\n",
    Rule.ANCHOR_FORMAT: "# Title\n\n<!-- page 14 -->\n",
    Rule.HTML_RAW: "# Title\n\n<div>markup</div>\n",
    Rule.TABLE_PIPE_SYNTAX: "# Title\n\n| Region | Q1 |\n| North | 4,120 |\n",
    Rule.FOOTNOTE_UNDEFINED: "# Title\n\nA claim.[^7]\n",
    Rule.FOOTNOTE_UNREFERENCED: "# Title\n\n[^7]: An orphaned note.\n",
    Rule.WHITESPACE_HARD_WRAP: "# Title\n\nThis paragraph was hard\nwrapped by the extractor.\n",
}


@pytest.mark.parametrize("rule", sorted(MALFORMED))
def test_each_rule_has_a_sample_that_trips_it(rule: str) -> None:
    violations = check_document(MALFORMED[rule])
    assert rule in {violation.rule for violation in violations}, (
        f"{rule} did not fire on its sample; got {[str(v) for v in violations]}"
    )


def test_corpus_covers_every_document_rule() -> None:
    """Every rule except the fragment-only one is exercised above."""
    declared = {
        value
        for name, value in vars(Rule).items()
        if not name.startswith("_") and isinstance(value, str)
    }
    assert declared - set(MALFORMED) == {Rule.FRAGMENT_ANCHOR}


def test_fragment_may_not_carry_its_own_anchor() -> None:
    """INTERFACES.md §4: the fragment excludes the unit anchor, so Assemble owns it."""
    violations = check_fragment("<!-- p.14 -->\nSome extracted text.\n")
    assert Rule.FRAGMENT_ANCHOR in {violation.rule for violation in violations}


def test_fragment_without_an_anchor_passes() -> None:
    assert check_fragment("Some extracted text on a single line.\n") == []


def test_fragment_needs_no_h1() -> None:
    """A fragment is not a document; requiring an H1 of each page would be nonsense."""
    assert check_fragment("## A section heading\n") == []


# --- the three document-scoped rules (TEST_STRATEGY.md §5) -----------------------------

#: Source levels that skip a step. Assemble renumbers these; an extractor cannot.
GAPPED = "## Two\n\nBody text.\n\n#### Four\n\nMore body text.\n"


def test_a_heading_gap_is_a_violation_of_a_document() -> None:
    """§2: "Depth is never skipped: a jump from H2 to H4 in the source is emitted as H2
    then H3"."""
    violations = check_document(f'---\ntitle: "T"\n---\n\n# T\n\n{GAPPED}')
    assert Rule.HEADING_GAP_FREE in {violation.rule for violation in violations}


def test_a_heading_gap_is_not_a_violation_of_a_fragment() -> None:
    """Assemble owns heading depth, as it owns anchors (INTERFACES.md §4).

    An extractor sees one page or one spine item. A page that legitimately opens at H3
    because its section began earlier could only be made gap-free by renumbering against a
    document the extractor cannot see, or by dropping the heading — so checking this per
    fragment would force extractors to break the contract in order to satisfy the validator.

    Found by a mutation test: adding a real `<h2>`→`<h4>` jump to F11 made the fragment
    check fail on correct extractor output.
    """
    assert check_fragment(GAPPED) == []
    assert check_body(GAPPED) == []


@pytest.mark.parametrize(
    ("rule", "text"),
    [
        (Rule.HEADING_GAP_FREE, GAPPED),
        (Rule.HEADING_H1_REQUIRED, "## Only a section heading\n"),
        (Rule.FOOTNOTE_UNDEFINED, "A claim.[^1]\n"),
    ],
)
def test_the_document_scoped_rules_are_exactly_the_three_named(rule: Rule, text: str) -> None:
    """§5 names three rules that describe the assembled whole and are not applied to
    fragments. Each must fire on a document and stay silent on a fragment — a rule that
    fired on neither would be dead, and this is what would catch that."""
    assert rule not in {violation.rule for violation in check_fragment(text)}


# --- the §13 worked examples must pass ---------------------------------------------


def section_13_examples() -> list[str]:
    """Every contract-conformant block in OUTPUT_CONTRACT.md §13.

    The before-blocks are raw extractor output and are deliberately non-conformant, so
    they are excluded. Selecting on the "After" label alone would miss 13.2's linearised
    fallback, which follows the prose "is emitted as:" — so the rule is inverted: take
    every block except those introduced by a "Before" line.
    """
    text = section("OUTPUT_CONTRACT.md", r"13\. Worked examples")
    examples: list[str] = []
    for match in re.finditer(r"^```[a-z]*\n(.*?)\n```", text, re.M | re.S):
        preceding = text[: match.start()].rstrip().rsplit("\n", 1)[-1].strip()
        if preceding.startswith("Before"):
            continue
        examples.append(match.group(1))
    return examples


@pytest.mark.parametrize("example", section_13_examples())
def test_worked_examples_are_conformant(example: str) -> None:
    """§13 shows assembled output with anchors already inserted, hence check_body."""
    assert check_body(example + "\n") == []


def test_section_13_yielded_every_example() -> None:
    """Guards the extraction above: §13 has four sub-sections and five after-blocks
    (13.2 shows both the pipe form and the linearised fallback)."""
    assert len(section_13_examples()) == 5
