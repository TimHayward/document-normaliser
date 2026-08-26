"""PageRoute — decision D2, part 1 (PIPELINE.md §3).

A pure function over :class:`~pdfepub2md.schemas.PageSignals`. Purity is a requirement,
not a nicety: TEST_STRATEGY.md §4 calibrates the thresholds by replaying this decision
offline from recorded signals, "no reprocessing needed; the sidecar carries all inputs to
the decision". Any I/O here would break that.

PIPELINE.md §3 marks every number below ASSUMPTION and says the calibration *method*, not
the initial values, is the contract — hence :class:`RoutingThresholds`, which the sweep
tool varies while the rule order stays fixed.
"""

from __future__ import annotations

from dataclasses import dataclass

from pdfepub2md.schemas import PageSignals, RouteChoice, RouteDecision


@dataclass(frozen=True, slots=True)
class RoutingThresholds:
    """The §3 operating points.

    ``min_lexicon_hit_rate`` was confirmed at 0.40 by the R8 calibration sweep rather
    than merely inherited: measured separation on the calibration corpus was 0.790 for
    real text against 0.024 for mis-mapped text, so 0.40 sits mid-gap.

    Setting it to ``None`` disables rule 3. That is the correct way to turn the rule off,
    and it is not the same as supplying an empty vocabulary — an empty wordlist scores
    every page 0.0 and would route an entire document to OCR, which is the most expensive
    possible way to express "I have no dictionary".
    """

    min_chars: int = 32
    max_replacement_ratio: float = 0.05
    min_lexicon_hit_rate: float | None = 0.40
    scanned_image_coverage: float = 0.90
    scanned_max_chars: int = 200


DEFAULT_THRESHOLDS = RoutingThresholds()


def route_page(
    page: int, signals: PageSignals, thresholds: RoutingThresholds = DEFAULT_THRESHOLDS
) -> RouteDecision:
    """Choose a route for one page, recording which rule fired.

    The rules are evaluated in order and the first match wins; ``rule_fired`` records
    which, so a recalibration can tell a blank page (rule 1) apart from a garbled text
    layer (rule 3) even though both routed to OCR.

    Note the return type cannot express ``vision``: escalation to the vision path happens
    only out of the OCR stage (PIPELINE.md §5), never from routing. RISKS.md R4 counts
    that as one of the structural caps on vision cost.
    """
    # Rule 1: too little text to be a text layer. PIPELINE.md §3 notes blank pages
    # resolve here — OCR of an empty render yields no words, and the page emits nothing
    # but its anchor.
    if signals.chars < thresholds.min_chars:
        return _decision(page, RouteChoice.OCR, signals, 1)

    # Rule 2: replacement-heavy text means a broken ToUnicode map.
    if signals.replacement_ratio >= thresholds.max_replacement_ratio:
        return _decision(page, RouteChoice.OCR, signals, 2)

    # Rule 3: glyphs extract but decode wrongly — the text layer is garbage. This is the
    # only rule that can catch a ToUnicode map producing valid-but-wrong characters,
    # because such text carries no U+FFFD for rule 2 to see.
    if (
        thresholds.min_lexicon_hit_rate is not None
        and signals.lexicon_hit_rate < thresholds.min_lexicon_hit_rate
    ):
        return _decision(page, RouteChoice.OCR, signals, 3)

    # Rule 4: a scanned page carrying a little stray text furniture.
    if (
        signals.image_coverage >= thresholds.scanned_image_coverage
        and signals.chars < thresholds.scanned_max_chars
    ):
        return _decision(page, RouteChoice.OCR, signals, 4)

    # Rule 5: a usable text layer.
    return _decision(page, RouteChoice.TEXT_LAYER, signals, 5)


def _decision(page: int, route: RouteChoice, signals: PageSignals, rule: int) -> RouteDecision:
    return RouteDecision(page=page, route=route, signals=signals, rule_fired=rule)
