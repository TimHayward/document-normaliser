"""RISKS.md R4's cost model.

R4 is filed as a *method* under the no-invented-figures constraint, and the tests reflect
that: they check the arithmetic that is exactly computable, and they check that the terms
which are *not* measured stay visibly unmeasured. The second half matters more. A cost model
that quietly filled in a plausible number would produce a per-page cost, and a per-page cost
would settle R3's `double_pass` default on evidence nobody gathered.
"""

from __future__ import annotations

import math

import pytest

from pdfepub2md.calibration.cost import (
    TOKEN_PATCH,
    PageCost,
    bundle_input_tokens,
    capped,
    page_cost,
    visual_tokens,
)
from pdfepub2md.extract.ocr import RENDER_DPI
from pdfepub2md.extract.vision.client import MAX_IMAGE_EDGE

#: A4 at §5's render resolution — what every escalated page starts as.
A4_RENDERED = (round(595 * RENDER_DPI / 72), round(842 * RENDER_DPI / 72))


# --- the exact term -------------------------------------------------------------------


def test_visual_tokens_follow_the_verified_formula() -> None:
    """R4's verified basis: ceil(width/28) x ceil(height/28)."""
    assert visual_tokens(TOKEN_PATCH, TOKEN_PATCH) == 1
    assert visual_tokens(TOKEN_PATCH * 3, TOKEN_PATCH * 4) == 12


def test_a_partial_patch_counts_as_a_whole_one() -> None:
    """Ceiling, not rounding: one pixel over a patch boundary is another patch billed."""
    assert visual_tokens(TOKEN_PATCH + 1, TOKEN_PATCH) == 2
    assert visual_tokens(1, 1) == 1


@pytest.mark.parametrize(("width", "height"), [(100, 200), (2479, 3508), (1, 5000)])
def test_the_formula_matches_a_direct_computation(width: int, height: int) -> None:
    assert visual_tokens(width, height) == math.ceil(width / 28) * math.ceil(height / 28)


# --- the cap, which is the lever ------------------------------------------------------


def test_an_image_within_the_cap_is_sent_unchanged() -> None:
    assert capped(800, 1000) == (800, 1000)


def test_the_longest_side_is_what_the_cap_applies_to() -> None:
    """Longest side, not width: a landscape page must be capped on its width and a portrait
    one on its height, or one orientation would go out at full size."""
    assert max(capped(4000, 1000)) == MAX_IMAGE_EDGE
    assert max(capped(1000, 4000)) == MAX_IMAGE_EDGE


def test_the_cap_preserves_the_aspect_ratio() -> None:
    width, height = capped(*A4_RENDERED)
    before = A4_RENDERED[0] / A4_RENDERED[1]
    assert abs(width / height - before) < 0.01


def test_the_cap_is_the_largest_single_saving_in_the_model() -> None:
    """Measured rather than asserted in advance: a 300 dpi A4 page costs 11,214 visual
    tokens uncapped and 4,424 capped. The cap is already in force, and knowing its size is
    worth having even while the rest of R4 is unmeasured."""
    uncapped = visual_tokens(*A4_RENDERED)
    sent = visual_tokens(*capped(*A4_RENDERED))
    assert sent < uncapped / 2, f"{sent} of {uncapped} — the cap has stopped paying for itself"


def test_a_degenerate_image_never_caps_to_nothing() -> None:
    """A one-pixel-wide strip must still round to at least one pixel, not zero: a zero
    dimension would make the cost model report a free page."""
    width, height = capped(1, 100_000)
    assert width >= 1 and height >= 1
    assert visual_tokens(width, height) > 0


# --- provenance -----------------------------------------------------------------------


def test_a_page_cost_is_incomplete_while_any_term_is_unmeasured() -> None:
    """The property the whole module exists to preserve. R4 names three per-page terms and
    only one of them can be computed offline."""
    cost = page_cost(*A4_RENDERED, 367, prompt_tokens_measured=False)
    assert not cost.complete

    estimated_prompt = page_cost(*A4_RENDERED, 367, prompt_tokens_measured=True)
    assert not estimated_prompt.complete, "output tokens are still unmeasured"

    measured = page_cost(
        *A4_RENDERED, 367, prompt_tokens_measured=True, output_tokens=900
    )
    assert measured.complete


def test_output_tokens_are_absent_rather_than_zero() -> None:
    """`None`, not 0. A zero would flow through any sum as a real measurement of a page that
    cost nothing to answer, which is the specific way an unmeasured term becomes a claim."""
    assert page_cost(*A4_RENDERED, 367, prompt_tokens_measured=False).output_tokens is None


def test_the_cost_records_the_dimensions_actually_sent() -> None:
    """Not the render's. The bill is for what went over the wire."""
    cost = page_cost(*A4_RENDERED, 367, prompt_tokens_measured=False)
    assert (cost.width, cost.height) == capped(*A4_RENDERED)
    assert cost.visual_tokens == visual_tokens(cost.width, cost.height)


# --- double pass and bundles ----------------------------------------------------------


def test_double_pass_doubles_the_input_side() -> None:
    """R4: "doubled where double_pass is on". This is the number R3's deferred decision
    turns on, which is why it is arithmetic here rather than a rule of thumb."""
    single = page_cost(*A4_RENDERED, 367, prompt_tokens_measured=False)
    double = page_cost(*A4_RENDERED, 367, prompt_tokens_measured=False, double_pass=True)
    assert double.input_tokens == single.input_tokens * 2


def test_the_bundle_term_is_escalation_rate_times_pages_times_page_cost() -> None:
    cost = page_cost(*A4_RENDERED, 367, prompt_tokens_measured=False)
    assert bundle_input_tokens(cost, pages=100, escalation_rate=0.10) == pytest.approx(
        cost.input_tokens * 10
    )


def test_a_bundle_that_never_escalates_costs_nothing() -> None:
    """The structural cap R4 relies on: escalation is reachable only from the OCR stage, so
    a bundle of born-digital files spends nothing on vision however large it is."""
    cost = page_cost(*A4_RENDERED, 367, prompt_tokens_measured=False)
    assert bundle_input_tokens(cost, pages=10_000, escalation_rate=0.0) == 0


def test_the_bundle_term_is_input_only_and_says_so() -> None:
    """It cannot include output tokens, because those are unmeasured. The function returning
    input only — rather than a total that silently omitted them — is what stops the figure
    from reading as a complete cost."""
    cost = PageCost(
        width=1555,
        height=2200,
        visual_tokens=4424,
        prompt_tokens=367,
        prompt_tokens_measured=False,
        output_tokens=None,
    )
    assert bundle_input_tokens(cost, pages=10, escalation_rate=1.0) == cost.input_tokens * 10
