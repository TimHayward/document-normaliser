"""Deliberate defects, for verifying that the harness detects them.

The last item on the build plan's verification list: "the M4 gate fails on a deliberately
degraded build and passes on baseline". Every other test in this repository asks whether the
code is right. These ask whether the *tests* would notice if it were not — which nothing else
checks, and which a suite this size cannot simply be assumed to do.

A mutant is a small, surgical degradation of production behaviour, chosen to break exactly
one guarantee the framework makes. Each names the check that must catch it. The checks are
the real ones — the committed goldens, the committed calibration records, `check_document`,
the baseline comparison — not restatements of them, because a harness that only detects
faults in a copy of itself has proved nothing about the artefacts CI actually runs.

They are applied with `monkeypatch` and are therefore confined to the test that requests
one. Nothing here is importable by the package, and no mutation survives its test.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from importlib import import_module

import pytest

from pdfepub2md.calibration.sweep import Candidate
from pdfepub2md.extract.ocr import (
    DEFAULT_OCR_THRESHOLDS,
    OcrMetrics,
    OcrResult,
    OcrThresholds,
    OcrVerdict,
)
from pdfepub2md.pdf.route import DEFAULT_THRESHOLDS
from pdfepub2md.schemas import StructuralEntry


@dataclass(frozen=True, slots=True)
class Mutant:
    """One deliberate defect, and the guarantee it breaks."""

    name: str
    breaks: str
    """The framework guarantee this defeats, in the framework's own terms."""

    apply: Callable[[pytest.MonkeyPatch], None]


# --- OUTPUT_CONTRACT.md ---------------------------------------------------------------


def emit_raw_html(monkeypatch: pytest.MonkeyPatch) -> None:
    """§7: raw HTML is permitted only as the specified comments.

    A plausible regression rather than a contrived one: an extractor that stopped stripping
    a tag would produce exactly this, and every emitted document would carry it.
    """
    module = import_module("pdfepub2md.assemble.assemble")

    original = module._render

    def degraded(blocks: list[str], identity: object) -> str:
        return original([*blocks, "<div>leaked markup</div>"], identity)  # type: ignore[arg-type]

    monkeypatch.setattr(module, "_render", degraded)


def skip_a_heading_level(monkeypatch: pytest.MonkeyPatch) -> None:
    """§2: "Depth is never skipped: a jump from H2 to H4 in the source is emitted as H2
    then H3."

    The mutation restores the *source's* levels, which is what the code would do if
    `_normalise_headings` were ever simplified to trust what arrived.

    It has to be applied to an EPUB to land. PDF heading levels are ranked from the
    document's distinct font sizes and come out contiguous by construction, so no PDF
    fixture can carry a gap however it is written — a version of this mutant aimed at F04
    changed nothing at all, which is how that was discovered. F11's second chapter jumps
    `<h2>` to `<h4>`, as real books do.
    """
    module = import_module("pdfepub2md.assemble.assemble")

    def degraded(body: list[str], title: str) -> tuple[list[str], list[StructuralEntry]]:
        output = [f"# {title}"]
        entries = [StructuralEntry(level=1, text=title, anchor=module._first_anchor(body))]
        anchor = entries[0].anchor
        for line in body:
            if module._is_anchor(line):
                anchor = module._anchor_label(line)
                output.append(line)
                continue
            match = module._HEADING_RE.match(line)
            if match is None:
                output.append(line)
                continue
            level = max(len(match.group(1)), 2)
            text = match.group(2).strip()
            output.append(f"{'#' * level} {text}")
            entries.append(StructuralEntry(level=level, text=text, anchor=anchor))
        return output, entries

    monkeypatch.setattr(module, "_normalise_headings", degraded)


def change_the_front_matter(monkeypatch: pytest.MonkeyPatch) -> None:
    """§11 fixes the front-matter fields. A changed `generator` string is the mildest
    possible output change — nothing about the text moves — so it is the sharpest test of
    whether a golden diff is actually comparing bytes."""
    module = import_module("pdfepub2md.assemble.assemble")

    monkeypatch.setattr(module, "APPLICATION", "pdfepub2md 0.0.0-degraded")


# --- PIPELINE.md ----------------------------------------------------------------------


def disable_routing_rule_3(monkeypatch: pytest.MonkeyPatch) -> None:
    """§3 rule 3: a text layer that extracts but does not decode routes to `ocr`.

    Disabling it sends F10b's mis-decoded layer straight to the text-layer route, which is
    the failure R8 was filed for: fluent, confident nonsense in the output.
    """
    inventory = import_module("pdfepub2md.pdf.inventory")
    without_rule_3 = replace(DEFAULT_THRESHOLDS, min_lexicon_hit_rate=None)
    original = inventory.route_page

    # `inventory_for_path` binds DEFAULT_THRESHOLDS as a default argument at definition
    # time, so patching the module constant would be inert — a mutant that silently failed
    # to mutate would make this whole module report a detection it never made. Patching the
    # evaluator `inventory` calls is the mutation that actually lands. `original` is captured
    # before the patch, or the replacement would call itself.
    def degraded(page: int, signals: object, thresholds: object = None) -> object:
        return original(page, signals, without_rule_3)

    monkeypatch.setattr(inventory, "route_page", degraded)


def restore_the_r13_shortcut(monkeypatch: pytest.MonkeyPatch) -> None:
    """RISKS.md R13, put back exactly as it was.

    An empty OCR result is read as "the page is blank" without consulting `image_coverage`,
    so a scan degraded past legibility is emitted as an empty page at status `ok` and its
    whole content is lost silently. This is the most serious mutant here, and the one whose
    detection matters most: the defect shipped once and nothing caught it.
    """
    module = import_module("pdfepub2md.extract.ocr")
    scanned = import_module("pdfepub2md.extract.scanned")

    def degraded(
        result: OcrResult,
        thresholds: OcrThresholds = DEFAULT_OCR_THRESHOLDS,
        *,
        image_coverage: float,
    ) -> OcrMetrics:
        if result.is_empty:
            return OcrMetrics(
                page_conf=0.0, low_frac=0.0, verdict=OcrVerdict.EMPTY, word_count=0
            )
        return module.assess(result, thresholds, image_coverage=image_coverage)

    monkeypatch.setattr(scanned, "assess", degraded)


def accept_every_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """Decision D3: never silent. §5's bands exist so an unreadable page says so.

    Accepting everything is the degradation D3 was written against, and it is what a build
    would do if the acceptance test were ever inverted or the thresholds zeroed.
    """
    scanned = import_module("pdfepub2md.extract.scanned")

    def degraded(
        result: OcrResult,
        thresholds: OcrThresholds = DEFAULT_OCR_THRESHOLDS,
        *,
        image_coverage: float,
    ) -> OcrMetrics:
        from pdfepub2md.extract.ocr import low_fraction, page_confidence

        return OcrMetrics(
            page_conf=page_confidence(result),
            low_frac=low_fraction(result),
            verdict=OcrVerdict.ACCEPT,
            word_count=sum(1 for word in result.words if word.text.strip()),
        )

    monkeypatch.setattr(scanned, "assess", degraded)


# --- TEST_STRATEGY.md §4 --------------------------------------------------------------


def loosen_the_acceptance_band(monkeypatch: pytest.MonkeyPatch) -> None:
    """§5's `accept_low_frac`, moved from 0.10 to 0.20 without re-running the sweep.

    The one axis the calibration corpus genuinely discriminates, and it discriminates in the
    dangerous direction: at 0.20 a page that read 15 words of ~142 reaches `ok`. This is the
    change §4 exists to prevent being made on taste, so the gate has to notice it.
    """
    module = import_module("pdfepub2md.calibration.sweep")

    loosened = Candidate(ocr=replace(DEFAULT_OCR_THRESHOLDS, accept_low_frac=0.20))
    monkeypatch.setattr(module, "shipped", lambda: loosened)


#: Every mutant, for the coverage assertion in the regression-detection module.
MUTANTS = (
    Mutant("emit_raw_html", "OUTPUT_CONTRACT.md §7 (no raw HTML)", emit_raw_html),
    Mutant(
        "skip_a_heading_level",
        "OUTPUT_CONTRACT.md §2 (gap-free depth)",
        skip_a_heading_level,
    ),
    Mutant(
        "change_the_front_matter",
        "OUTPUT_CONTRACT.md §11 (front matter)",
        change_the_front_matter,
    ),
    Mutant("disable_routing_rule_3", "PIPELINE.md §3 rule 3", disable_routing_rule_3),
    Mutant(
        "restore_the_r13_shortcut",
        "RISKS.md R13 (blank vs unreadable)",
        restore_the_r13_shortcut,
    ),
    Mutant("accept_every_page", "PIPELINE.md §5 bands / decision D3", accept_every_page),
    Mutant(
        "loosen_the_acceptance_band",
        "TEST_STRATEGY.md §4 (calibrated thresholds)",
        loosen_the_acceptance_band,
    ),
)
