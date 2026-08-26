"""Does the harness actually detect a degraded build?

The build plan's last verification item: "the M4 gate fails on a deliberately degraded build
and passes on baseline". Every other module here asks whether the code is right; this one
asks whether the tests would notice if it were not.

That question is not rhetorical. Two of the mutants below reproduce defects that were
genuinely in this repository and that the suite at the time did *not* catch — the R13 blank/
unreadable conflation, which emitted whole scanned pages as empty at status `ok`, and a
loosened acceptance band, which the calibration corpus only discriminated once the fixture
ladder was made fine enough to have records near the boundary. A suite can be large, green,
and blind, and the only way to know which it is, is to break something on purpose.

Each test applies one mutant from `tests/mutants.py` and asserts a *real* check rejects it:
the committed goldens, the committed calibration records, `check_document`, the baseline
comparison. Checking a mutation against a restatement of the check would prove nothing about
the artefacts CI runs.

Every test here has the same shape, and the shape is the point:

    1. assert the check passes on the current build   (no vacuous pass)
    2. apply the mutant
    3. assert the same check now fails

Step 1 is not decoration. Without it a check that had broken — a golden gone stale, a
validator returning early — would pass step 3 for the wrong reason, and this module would
report that the harness works precisely when it had stopped working.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pdfepub2md.calibration import compare, grid, read_records, sweep
from pdfepub2md.calibration.sweep import best, judgeable, scores_escalation, shipped
from pdfepub2md.contract import check_document
from pdfepub2md.extract.ocr import OcrResult, OcrVerdict, assess
from pdfepub2md.extract.tesseract import available
from pdfepub2md.pdf.inventory import inventory_for_path
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.schemas import PageStatus, RouteChoice
from tests import mutants
from tests.fixtures.gen.epubs import f11_standard_epub3
from tests.fixtures.gen.pdfs import f10b_mis_decoded_text_layer
from tests.test_golden import GOLDEN, convert

CALIBRATION = Path(__file__).parent / "fixtures" / "calibration.ndjson"


# --- OUTPUT_CONTRACT.md: the validator every golden and gate test runs -----------------


def test_raw_html_in_the_output_is_caught(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """§7 permits raw HTML only as the specified comments."""
    assert check_document(convert("F01", tmp_path / "clean")) == []

    mutants.emit_raw_html(monkeypatch)
    violations = check_document(convert("F01", tmp_path / "degraded"))
    assert violations, "raw markup reached the output and the contract validator allowed it"


def test_a_skipped_heading_level_is_caught(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """§2: "Depth is never skipped". F11's second chapter jumps `<h2>` to `<h4>`.

    This test found something. Aimed at F04 it passed vacuously — the mutation changed the
    output not at all, because PDF heading levels are ranked from distinct font sizes and
    arrive contiguous whatever the source does. §2's repair was reachable only through the
    EPUB route and no fixture exercised it, so the rule had no end-to-end true positive at
    all. F11 now carries the jump.
    """
    assert check_document(convert("F11", tmp_path / "clean")) == []

    mutants.skip_a_heading_level(monkeypatch)
    violations = check_document(convert("F11", tmp_path / "degraded"))
    assert violations, "a heading level was skipped and the contract validator allowed it"
    assert any(violation.rule == "heading.gap_free" for violation in violations), (
        f"the gap was not what was caught; got {[v.rule for v in violations]}"
    )


def test_the_heading_gap_fixture_actually_contains_a_gap() -> None:
    """The precondition for the test above, asserted separately so its failure is legible.

    If F11's source stops jumping a level, the mutant silently stops mutating and the test
    above passes while checking nothing — which is exactly what it did against F04.
    """
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(f11_standard_epub3().data)) as archive:
        chapter = archive.read("OEBPS/ch02.xhtml").decode("utf-8")

    assert "<h2>" in chapter, "F11's second chapter has no h2 to jump from"
    assert "<h4>" in chapter and "<h3>" not in chapter, (
        "F11 no longer skips a heading level, so §2's repair has no fixture"
    )


# --- TEST_STRATEGY.md §3 layer 1: the committed goldens --------------------------------


def test_the_golden_diff_catches_a_front_matter_change(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The mildest output change there is: one string in the front matter, no text moved.

    A golden diff that missed this would be comparing something other than bytes — which is
    exactly what would have happened had the fixtures stayed non-reproducible, since the
    obvious repair for a `sha256` that drifts every run is to stop comparing it.
    """
    golden = (GOLDEN / "F01.md").read_text(encoding="utf-8")
    assert convert("F01", tmp_path / "clean") == golden

    mutants.change_the_front_matter(monkeypatch)
    assert convert("F01", tmp_path / "degraded") != golden


def test_the_golden_diff_catches_a_body_change(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """And the same for the body, so the previous test cannot be passing on the front
    matter alone."""
    golden = (GOLDEN / "F01.md").read_text(encoding="utf-8")
    mutants.emit_raw_html(monkeypatch)
    assert convert("F01", tmp_path / "degraded") != golden


# --- PIPELINE.md §3: routing ----------------------------------------------------------


def test_a_disabled_routing_rule_is_caught(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Rule 3 is the only thing standing between a mis-decoded text layer and the output.

    Before R8 this rule had zero true positives, and nothing in the suite noticed, because
    no fixture exercised it. F10b exists so that disabling it changes an observable.
    """
    path = tmp_path / "F10b.pdf"
    path.write_bytes(f10b_mis_decoded_text_layer().data)
    reader = PyMuPdfReader()

    decision = inventory_for_path(reader, path).route_for(1)
    assert decision.route is RouteChoice.OCR and decision.rule_fired == 3

    mutants.disable_routing_rule_3(monkeypatch)
    degraded = inventory_for_path(reader, path).route_for(1)
    assert degraded.route is RouteChoice.TEXT_LAYER, (
        "rule 3 was disabled and routing did not change — the rule is not load-bearing, "
        "or the fixture stopped exercising it"
    )


# --- RISKS.md R13 ---------------------------------------------------------------------


def test_the_r13_conflation_is_caught_at_the_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The defect that shipped: an empty OCR result read as "blank page" without consulting
    how much ink is on it.

    Checked here at `assess` rather than through the pipeline because that is where the
    decision lives, and because the check has to distinguish the two cases in *both*
    directions — a mutant that made everything escalate would also "fail" a one-sided test
    while being a different bug entirely.
    """
    empty = OcrResult(words=())
    assert assess(empty, image_coverage=0.0).verdict is OcrVerdict.EMPTY
    assert assess(empty, image_coverage=0.99).verdict is OcrVerdict.ESCALATE


@pytest.mark.slow
@pytest.mark.skipif(not available(), reason="Tesseract is not installed")
def test_the_r13_conflation_is_caught_end_to_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """And through the pipeline, which is where the loss would actually have happened.

    F07 degraded past legibility reads nothing at all. With the shortcut restored, its pages
    come back `ok` and empty — the whole page gone, with the sidecar reporting success.
    """
    from pdfepub2md.convert import convert_pdf
    from pdfepub2md.extract.tesseract import TesseractEngine
    from pdfepub2md.schemas import JobFlags
    from pdfepub2md.store import Storage
    from tests.fixtures.gen.scans import Degradation, f07_degraded_scan

    destroyed = f07_degraded_scan(Degradation(blur=0.5, noise=0.40, skew=1.0, scale=0.70))
    path = tmp_path / "destroyed.pdf"
    path.write_bytes(destroyed.data)

    def run() -> list[PageStatus]:
        result = convert_pdf(
            PyMuPdfReader(),
            Storage(tmp_path / f"data{len(list(tmp_path.iterdir()))}").ensure(),
            path,
            flags=JobFlags(allow_vision=False),
            ocr_engine=TesseractEngine(),
            original_name="destroyed.pdf",
        )
        return [page.status for page in result.results]

    assert PageStatus.OK not in run(), "an unreadable page is already reaching ok"

    mutants.restore_the_r13_shortcut(monkeypatch)
    assert PageStatus.OK in run(), (
        "the R13 shortcut was restored and no page reached ok — the fixture no longer "
        "produces an empty OCR result, so this defect would now go undetected"
    )


# --- TEST_STRATEGY.md §4: the calibration gate ----------------------------------------


def test_the_calibration_gate_catches_a_loosened_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§4: "this method, not the initial values, is the contract".

    The gate's whole job is to fail when a §5 threshold moves without the sweep being
    re-run. That is only possible if the corpus has records near the boundary — the first
    calibration set did not, and every candidate scored identically, which would have made
    this gate pass on any threshold at all.
    """
    records = read_records(CALIBRATION)
    pool = judgeable(grid(), escalation_scored=scores_escalation(records))

    chosen = best(sweep(records, pool))
    assert chosen is not None and chosen.candidate == shipped()

    mutants.loosen_the_acceptance_band(monkeypatch)
    from pdfepub2md.calibration.sweep import shipped as mutated_shipped

    pool = judgeable(grid(), escalation_scored=scores_escalation(records))
    chosen = best(sweep(records, pool))
    assert chosen is not None
    assert chosen.candidate != mutated_shipped(), (
        "the acceptance band was loosened past the only boundary this corpus discriminates "
        "and the sweep still elected it; the calibration gate is not load-bearing"
    )


def test_the_corpus_still_discriminates_the_axis_the_gate_depends_on() -> None:
    """The precondition for the test above, asserted separately so its failure is legible.

    If the calibration records ever stop separating `accept_low_frac` 0.10 from 0.20, the
    gate silently becomes a formality — it would keep passing while checking nothing.
    """
    from dataclasses import replace as dc_replace

    from pdfepub2md.calibration.sweep import Candidate, evaluate
    from pdfepub2md.extract.ocr import DEFAULT_OCR_THRESHOLDS

    records = read_records(CALIBRATION)
    strict = evaluate(records, Candidate(ocr=DEFAULT_OCR_THRESHOLDS))
    loose = evaluate(
        records, Candidate(ocr=dc_replace(DEFAULT_OCR_THRESHOLDS, accept_low_frac=0.20))
    )
    assert loose.fabrications_accepted > strict.fabrications_accepted


# --- TEST_STRATEGY.md §3 layer 2: the metric envelope ----------------------------------


@pytest.mark.slow
@pytest.mark.skipif(not available(), reason="Tesseract is not installed")
def test_the_metric_envelope_catches_a_silently_accepted_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Decision D3, through §3's envelope: a build that accepted everything.

    F07 is degraded past legibility and its pages must not reach `ok`. The baseline records
    them as `failed`; accepting them is a status change in the improving direction, which
    the envelope's one-sided rule deliberately permits — so what catches it is the word
    error rate, and this test exists to confirm that something does.
    """
    from pdfepub2md.calibration import read_baseline
    from tests.metrics import measure

    recorded = read_baseline(Path(__file__).parent / "baseline.json")
    assert compare(recorded["F07"], measure("F07", tmp_path / "clean")) == []

    mutants.accept_every_page(monkeypatch)
    regressions = compare(recorded["F07"], measure("F07", tmp_path / "degraded"))
    assert regressions, (
        "every page was accepted regardless of confidence and the metric envelope reported "
        "no regression"
    )


# --- the seam ---------------------------------------------------------------------------


def test_the_seam_check_would_catch_a_planted_import(tmp_path: Path) -> None:
    """RISKS.md R1's backstop, verified against a tree that violates it.

    The seam test greps the source tree, so mutating the build would mean writing a real
    import into a real module. Running its logic over a planted tree proves the same thing
    without editing the repository under test.
    """
    from tests.test_seam import _IMPORT_RE

    clean = tmp_path / "clean.py"
    clean.write_text("from pdfepub2md.pdf.reader import PdfReader\n", encoding="utf-8")
    assert _IMPORT_RE.search(clean.read_text(encoding="utf-8")) is None

    for line in ("import fitz", "import pymupdf", "from fitz import open", "    import pymupdf"):
        planted = tmp_path / "planted.py"
        planted.write_text(f"{line}\n", encoding="utf-8")
        assert _IMPORT_RE.search(planted.read_text(encoding="utf-8")), f"missed {line!r}"


# --- coverage of the registry ----------------------------------------------------------


def test_every_mutant_is_exercised() -> None:
    """A mutant nobody applies is a defect nobody checks for. This module is the only
    consumer of the registry, so the coverage claim can be made mechanically."""
    source = Path(__file__).read_text(encoding="utf-8")
    unused = [mutant.name for mutant in mutants.MUTANTS if f"mutants.{mutant.name}(" not in source]
    assert unused == [], f"mutants defined but never applied: {unused}"
