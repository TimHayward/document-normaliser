"""R4's cost measurement method (RISKS.md R4, executed in WP11).

R4 is filed as a *method* rather than a figure, under the framework's no-invented-figures
constraint, and it names three terms per escalated page:

1. **Visual tokens** of the capped render — "computable exactly from pixel dimensions",
   at ``ceil(width/28) * ceil(height/28)``.
2. **Prompt tokens** — fixed, "count once via count_tokens".
3. **Output tokens** — "measured empirically over the F06/F07 sweep from real responses".

Per bundle: escalation rate × pages × per-page cost, doubled where `double_pass` is on.

**Only the first is measured here, and the report says so.** `count_tokens` is a network
call, and output tokens require real model responses; this deployment has neither an API key
nor a recorded cassette. Estimating them and presenting the result as R4's measurement would
resolve, on paper, the exact decision R4 exists to keep open — R3's `double_pass` default is
a cost-versus-assurance trade, and a fabricated cost figure would settle it with a number
nobody measured.

So :class:`PageCost` carries each term separately along with whether it was measured, and
:func:`report` prints the parts that are known beside the parts that are not. What can be
said exactly is worth having: the visual-token term dominates the input side, the image cap
is the lever that controls it, and both are computable today.

No monetary conversion. R4: "Monetary conversion uses the Anthropic pricing page current at
measurement time; no rate is asserted here."
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from pdfepub2md.extract.vision.client import MAX_IMAGE_EDGE

#: Verified in R4: an image costs ``ceil(width/28) * ceil(height/28)`` visual tokens.
TOKEN_PATCH = 28


def visual_tokens(width: int, height: int) -> int:
    """Exact visual-token count for an image of these pixel dimensions."""
    return math.ceil(width / TOKEN_PATCH) * math.ceil(height / TOKEN_PATCH)


def capped(width: int, height: int, max_edge: int = MAX_IMAGE_EDGE) -> tuple[int, int]:
    """The dimensions actually sent, after §6's longest-side cap.

    The cap is the only structural control on the input side of the bill, so the cost model
    has to apply it rather than describe the render: a 300 dpi A4 page is about 2480×3508,
    which the 2200 cap reduces to roughly half the visual tokens.
    """
    longest = max(width, height)
    if longest <= max_edge:
        return width, height
    scale = max_edge / longest
    return max(1, round(width * scale)), max(1, round(height * scale))


@dataclass(frozen=True, slots=True)
class PageCost:
    """What one escalated page costs, term by term, with provenance."""

    width: int
    height: int
    """Pixel dimensions as sent, after the cap."""

    visual_tokens: int
    """Exact. Computed from the dimensions above."""

    prompt_tokens: int
    """The fixed instruction block. See ``prompt_tokens_measured``."""

    prompt_tokens_measured: bool
    """False when the figure is a local estimate rather than a `count_tokens` result.

    The distinction is the whole point of R4's phrasing: "count once via count_tokens" is a
    measurement, and ``bytes/4`` is a guess that happens to be in the right order of
    magnitude. A report that blurred them would let an unmeasured number settle a decision.
    """

    output_tokens: int | None
    """``None`` until real responses exist. R4 requires these to be measured over the
    F06/F07 sweep, and no cassette has been recorded."""

    double_pass: bool = False

    @property
    def input_tokens(self) -> int:
        return (self.visual_tokens + self.prompt_tokens) * (2 if self.double_pass else 1)

    @property
    def complete(self) -> bool:
        """Whether every term R4 names has actually been measured."""
        return self.prompt_tokens_measured and self.output_tokens is not None


def page_cost(
    width: int,
    height: int,
    prompt_tokens: int,
    *,
    prompt_tokens_measured: bool,
    output_tokens: int | None = None,
    double_pass: bool = False,
    max_edge: int = MAX_IMAGE_EDGE,
) -> PageCost:
    sent_width, sent_height = capped(width, height, max_edge)
    return PageCost(
        width=sent_width,
        height=sent_height,
        visual_tokens=visual_tokens(sent_width, sent_height),
        prompt_tokens=prompt_tokens,
        prompt_tokens_measured=prompt_tokens_measured,
        output_tokens=output_tokens,
        double_pass=double_pass,
    )


def bundle_input_tokens(cost: PageCost, pages: int, escalation_rate: float) -> float:
    """R4's per-bundle input term: escalation rate × pages × per-page cost.

    Input only, and deliberately: the output term is unmeasured, and returning a total that
    silently omitted it would understate the bill while looking complete.
    """
    return cost.input_tokens * pages * escalation_rate
