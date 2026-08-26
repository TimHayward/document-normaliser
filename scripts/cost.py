"""Execute R4's cost measurement method as far as it can be executed offline.

    uv run python scripts/cost.py
    uv run python scripts/cost.py --pages 400 --escalation 0.05

Reports what is exactly computable (visual tokens of the capped render, and the per-bundle
input term that follows from it) and states plainly what is not (prompt tokens via
`count_tokens`, and output tokens from real responses). RISKS.md R4 is a method under the
no-invented-figures constraint, so a report that filled those two in with estimates would
defeat it — and would settle R3's `double_pass` default on numbers nobody measured.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pdfepub2md.assemble.sidecar import LocalTokenCounter  # noqa: E402
from pdfepub2md.calibration.cost import (  # noqa: E402
    TOKEN_PATCH,
    bundle_input_tokens,
    capped,
    page_cost,
    visual_tokens,
)
from pdfepub2md.extract.ocr import RENDER_DPI  # noqa: E402
from pdfepub2md.extract.vision.client import MAX_IMAGE_EDGE  # noqa: E402
from pdfepub2md.extract.vision.prompt import EXTRACTION_PROMPT, PROMPT_VERSION  # noqa: E402

#: A4 at §5's render resolution, which is what every escalated page starts as.
A4_POINTS = (595.0, 842.0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", type=int, default=300, help="Pages in the notional bundle.")
    parser.add_argument(
        "--escalation",
        type=float,
        default=0.05,
        help=(
            "Escalation rate to project with. There is no measured figure for real traffic "
            "yet — the calibration corpus is degraded on purpose — so this is a dial, not a "
            "default worth trusting."
        ),
    )
    args = parser.parse_args()

    raw = tuple(round(point * RENDER_DPI / 72) for point in A4_POINTS)
    sent = capped(*raw)
    prompt_tokens = LocalTokenCounter().count(EXTRACTION_PROMPT)

    print(f"R4 cost measurement — prompt {PROMPT_VERSION}, render {RENDER_DPI} dpi\n")
    print("Per escalated page")
    print(f"  A4 rendered              {raw[0]} x {raw[1]} px")
    print(f"  after the {MAX_IMAGE_EDGE} px cap    {sent[0]} x {sent[1]} px")
    print(
        f"  visual tokens            {visual_tokens(*sent):,}  "
        f"(exact: ceil(w/{TOKEN_PATCH}) x ceil(h/{TOKEN_PATCH}))"
    )
    print(f"  uncapped would be        {visual_tokens(*raw):,}")
    print(f"  prompt tokens            ~{prompt_tokens:,}  ESTIMATED (bytes/4), not count_tokens")
    print("  output tokens            UNMEASURED — needs real responses over the F06/F07 sweep")

    single = page_cost(*raw, prompt_tokens, prompt_tokens_measured=False)
    double = page_cost(*raw, prompt_tokens, prompt_tokens_measured=False, double_pass=True)

    print("\nPer bundle input tokens (output term excluded — it is unmeasured)")
    print(f"  {args.pages} pages at {args.escalation:.0%} escalation")
    off = bundle_input_tokens(single, args.pages, args.escalation)
    on = bundle_input_tokens(double, args.pages, args.escalation)
    print(f"    double_pass off        {off:,.0f}")
    print(f"    double_pass on         {on:,.0f}")

    print(
        "\nR4 is NOT satisfied by this run. Two of its three per-page terms are unmeasured,\n"
        "so the per-page cost is not known and R3's double_pass default stays blocked. To\n"
        "finish it: count the prompt once via count_tokens, record vision cassettes over the\n"
        "F06/F07 sweep and take output tokens from the responses, and measure the escalation\n"
        "rate on real traffic via `calibrate.py record --sidecars`. No monetary rate is\n"
        "asserted here; R4 converts at the pricing current when the measurement is taken."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
