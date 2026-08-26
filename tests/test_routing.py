"""WP05 acceptance for the pure parts: signals arithmetic and the five routing rules.

No PDF is involved. That is the point — PIPELINE.md §3 is a pure function over signals so
TEST_STRATEGY.md §4 can replay it offline, and these tests exercise it the same way the
calibration sweep will.
"""

from __future__ import annotations

import pytest

from pdfepub2md.pdf import (
    EMPTY_LEXICON,
    Lexicon,
    RoutingThresholds,
    lexicon_hit_rate,
    route_page,
    signals_for,
)
from pdfepub2md.pdf.signals import replacement_ratio, tokens
from pdfepub2md.schemas import PageSignals, RouteChoice

# --- signals ------------------------------------------------------------------------


def test_tokens_are_alphabetic_and_at_least_three_characters() -> None:
    """PIPELINE.md §2 counts "alphabetic tokens of length ≥ 3"."""
    assert tokens("The 1893 ledger of J. Hartley & Co, up to date.") == [
        "the",
        "ledger",
        "hartley",
        "date",
    ]


def test_replacement_ratio_is_zero_for_empty_text() -> None:
    """§2 specifies 0 when chars is 0, rather than a division by zero."""
    assert replacement_ratio("") == 0.0


def test_replacement_ratio_counts_the_replacement_character() -> None:
    assert replacement_ratio("ab��") == 0.5


def test_membership_is_the_only_test() -> None:
    """RISKS.md R8: the document-attestation clause was removed from routing.

    Repetition within the document is no longer evidence of anything here, because a
    mis-mapped text layer repeats its garbage exactly as faithfully as prose repeats its
    vocabulary.
    """
    lexicon = Lexicon.from_words(["ledger"])
    assert lexicon.is_word("ledger")
    assert not lexicon.is_word("apparatus")


def test_lookup_is_case_and_form_normalised() -> None:
    """The tokeniser lowercases and applies NFC, so the wordlist must match on that form
    or every capitalised sentence opener would miss."""
    lexicon = Lexicon.from_words(["Ledger", " APPARATUS ", ""])
    assert lexicon.is_word("ledger")
    assert lexicon.is_word("apparatus")
    assert not lexicon.is_word("")


def test_garbled_text_scores_zero_against_a_real_vocabulary() -> None:
    garbled = "wkh dssdudwxv uhfrugv d ghilqlwh rxwfrph"
    lexicon = Lexicon.from_words(["the", "apparatus", "records", "definite", "outcome"])
    assert lexicon_hit_rate(garbled, lexicon) == 0.0


def test_real_prose_scores_high_against_a_real_vocabulary() -> None:
    prose = "the apparatus records a definite outcome"
    lexicon = Lexicon.from_words(["the", "apparatus", "records", "definite", "outcome"])
    assert lexicon_hit_rate(prose, lexicon) == 1.0


def test_repetition_alone_no_longer_earns_a_hit() -> None:
    """The regression this whole change exists to prevent.

    Under the old rule these two scored identically at 0.837 on a real corpus, because a
    consistent glyph mis-map is a bijection and preserves repetition exactly. Rule 3 had
    no discriminating power at all. Here the mis-mapped text repeats every token twice
    and still scores zero.
    """
    lexicon = Lexicon.from_words(["ledger", "records", "entry"])
    mis_mapped = "ohgjhu uhfrugv hqwub ohgjhu uhfrugv hqwub"
    assert lexicon_hit_rate(mis_mapped, lexicon) == 0.0


def test_an_empty_lexicon_scores_everything_zero() -> None:
    """Which is why disabling rule 3 means disabling the rule, not emptying the
    vocabulary — an empty wordlist would route an entire document to OCR."""
    assert lexicon_hit_rate("the apparatus records", EMPTY_LEXICON) == 0.0
    assert not EMPTY_LEXICON


def test_page_with_no_qualifying_tokens_scores_zero() -> None:
    lexicon = Lexicon.from_words(["one", "two", "three"])
    assert lexicon_hit_rate("1 2 3", lexicon) == 0.0


def test_image_coverage_is_clamped() -> None:
    """§2 clamps to 1 because overlapping image blocks can sum past the page area."""
    assert signals_for("text", 1.7, EMPTY_LEXICON).image_coverage == 1.0


# --- routing ------------------------------------------------------------------------


def signals(
    chars: int = 1000,
    replacement: float = 0.0,
    lexicon: float = 0.9,
    coverage: float = 0.0,
) -> PageSignals:
    return PageSignals(
        chars=chars,
        replacement_ratio=replacement,
        lexicon_hit_rate=lexicon,
        image_coverage=coverage,
    )


def test_rule_1_short_pages_route_to_ocr() -> None:
    decision = route_page(1, signals(chars=31))
    assert (decision.route, decision.rule_fired) == (RouteChoice.OCR, 1)


def test_rule_1_covers_blank_pages() -> None:
    """§3: blank pages resolve at rule 1; OCR of an empty render yields no words and the
    page emits nothing but its anchor."""
    decision = route_page(1, signals(chars=0, lexicon=0.0))
    assert decision.rule_fired == 1


def test_rule_2_replacement_heavy_text_routes_to_ocr() -> None:
    decision = route_page(2, signals(replacement=0.05))
    assert (decision.route, decision.rule_fired) == (RouteChoice.OCR, 2)


def test_rule_3_garbage_text_layer_routes_to_ocr() -> None:
    decision = route_page(3, signals(lexicon=0.39))
    assert (decision.route, decision.rule_fired) == (RouteChoice.OCR, 3)


def test_rule_4_scanned_page_with_stray_furniture_routes_to_ocr() -> None:
    decision = route_page(4, signals(chars=199, coverage=0.90))
    assert (decision.route, decision.rule_fired) == (RouteChoice.OCR, 4)


def test_rule_4_needs_both_conditions() -> None:
    """A full-page figure on a page that also carries real body text stays text_layer."""
    decision = route_page(4, signals(chars=1200, coverage=0.95))
    assert (decision.route, decision.rule_fired) == (RouteChoice.TEXT_LAYER, 5)


def test_rule_5_is_the_default() -> None:
    decision = route_page(5, signals())
    assert (decision.route, decision.rule_fired) == (RouteChoice.TEXT_LAYER, 5)


def test_rules_are_evaluated_in_order() -> None:
    """A page failing several rules reports the first one, so a recalibration can tell a
    blank page apart from a garbled text layer even though both route to OCR."""
    decision = route_page(1, signals(chars=0, replacement=0.9, lexicon=0.0, coverage=1.0))
    assert decision.rule_fired == 1


@pytest.mark.parametrize(
    ("chars", "expected"),
    [(31, RouteChoice.OCR), (32, RouteChoice.TEXT_LAYER)],
)
def test_rule_1_boundary_is_inclusive_below(chars: int, expected: RouteChoice) -> None:
    """§3 says ``chars < 32``, so 32 itself is a text layer."""
    assert route_page(1, signals(chars=chars)).route is expected


def test_thresholds_are_injectable_for_the_calibration_sweep() -> None:
    """TEST_STRATEGY.md §4 makes the calibration method the contract and the initial
    values merely an operating point, so the sweep must be able to vary them."""
    strict = RoutingThresholds(min_lexicon_hit_rate=0.95)
    page = signals(lexicon=0.90)
    assert route_page(1, page).route is RouteChoice.TEXT_LAYER
    assert route_page(1, page, strict).route is RouteChoice.OCR


def test_rule_3_can_be_disabled_without_emptying_the_vocabulary() -> None:
    """``--no-wordlist`` must turn the rule off, not starve it.

    A caller with no dictionary who instead supplied an empty one would score every page
    0.0 and send an entire document to OCR — the most expensive possible way to say "I
    cannot check spelling". Disabling is the cheap, correct expression of the same intent.
    """
    off = RoutingThresholds(min_lexicon_hit_rate=None)
    page = signals(lexicon=0.0)
    assert route_page(1, page).rule_fired == 3
    assert (route_page(1, page, off).route, route_page(1, page, off).rule_fired) == (
        RouteChoice.TEXT_LAYER,
        5,
    )


def test_routing_records_the_signals_that_drove_it() -> None:
    """METADATA_SCHEMA.md §2: signals are stored precisely so thresholds can be
    recalibrated offline without reprocessing files."""
    page = signals(chars=10)
    assert route_page(7, page).signals == page
