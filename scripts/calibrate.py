"""Record calibration data and sweep the §5 thresholds over it.

    # Capture the calibration set from the fixtures (slow: runs real OCR).
    uv run python scripts/calibrate.py record --out data/calibration.ndjson

    # Sweep the recorded set (fast: pure replay, no reprocessing).
    uv run python scripts/calibrate.py sweep data/calibration.ndjson

    # Replay real traffic instead, from the sidecars a production run wrote.
    uv run python scripts/calibrate.py record --sidecars data/out --out data/real.ndjson

TEST_STRATEGY.md §4 step 3 says to "publish the chosen operating point and the full sweep
table with the release", which is what ``sweep`` prints.

The split between the two subcommands is the point of the record format: recording runs OCR
over every page and takes minutes, sweeping replays 72 candidate threshold vectors over the
result in milliseconds. Anything that reprocessed per candidate could not be swept
exhaustively, and §4 would become an aspiration.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pdfepub2md.calibration import (
    CalibrationRecord,
    best,
    from_sidecar,
    grid,
    read_records,
    record_pdf,
    shipped,
    sweep,
    table,
    versions_in,
    write_records,
)
from pdfepub2md.calibration.sweep import evaluate, judgeable, scores_escalation
from pdfepub2md.extract.tesseract import TesseractEngine, available
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader


def capture_fixtures(destination: Path) -> list[CalibrationRecord]:
    """Record the F06/F07 sweep set (§4 step 1).

    §4 asks for "F07 variants swept across noise, blur, skew and dpi parameters", and the
    word that matters is *swept*. A handful of named operating points is not a sweep: the
    first attempt used five rungs, they turned out to be bimodal — clean, destroyed, and
    almost nothing between — and 71 of 72 candidate threshold vectors scored identically
    because no record ever landed near a band edge. A sweep that cannot separate the
    candidates has not calibrated anything.

    So the ladders below exist to populate the *middle*, between `page_conf` 60 and 90,
    where §5's flag band and its escalation clause actually decide something.

    Both are laddered because they fail differently, and the measurement corrected the
    expectation here: **scale** is the smooth one, giving a run of pages at confidence 57-68
    that still read ~200 words, while **noise** is the cliff — 0.04 reads 200 words at
    confidence 61, and 0.07 reads four. Noise on its own would have produced the same
    bimodal set as the first attempt, one rung lower.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tests.fixtures.gen.scans import (  # noqa: PLC0415 - test-only import
        F07_DEGRADATION,
        MILD_DEGRADATION,
        RECALL_COLLAPSE,
        Degradation,
        f06_clean_scan,
        f07_degraded_scan,
        f08_photographed_insert,
        f09_mixed_document,
    )

    # F07's other parameters held fixed so each ladder varies one thing at a time.
    def noisy(noise: float) -> Degradation:
        return Degradation(blur=0.4, noise=noise, skew=0.8, scale=0.75)

    def shrunk(scale: float) -> Degradation:
        return Degradation(blur=0.3, noise=0.02, skew=0.3, scale=scale)

    reader, engine = PyMuPdfReader(), TesseractEngine()
    variants = [
        ("F06", f06_clean_scan()),
        ("F07-mild", f07_degraded_scan(MILD_DEGRADATION)),
        ("F07-recall", f07_degraded_scan(RECALL_COLLAPSE)),
        ("F07", f07_degraded_scan(F07_DEGRADATION)),
        ("F07-heavy", f07_degraded_scan(Degradation(blur=0.5, noise=0.40, skew=1.0, scale=0.70))),
        ("F08", f08_photographed_insert()),
        ("F09", f09_mixed_document()),
    ]
    variants += [
        (f"noise-{noise:.2f}", f07_degraded_scan(noisy(noise)))
        for noise in (0.04, 0.07, 0.10, 0.14, 0.18, 0.22)
    ]
    variants += [
        (f"scale-{scale:.2f}", f07_degraded_scan(shrunk(scale)))
        for scale in (0.60, 0.50, 0.42)
    ]

    records: list[CalibrationRecord] = []
    for name, fixture in variants:
        path = destination.parent / f".{name}.pdf"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(fixture.data)
        try:
            captured = record_pdf(
                reader, engine, path, name, ground_truth=[" ".join(p) for p in fixture.pages]
            )
        finally:
            path.unlink(missing_ok=True)
        records.extend(captured)
        print(f"  {name}: {len(captured)} pages", flush=True)
    return records


def capture_sidecars(directory: Path) -> list[CalibrationRecord]:
    records: list[CalibrationRecord] = []
    for path in sorted(directory.rglob("*.metadata.json")):
        records.extend(from_sidecar(path))
    return records


def command_record(args: argparse.Namespace) -> int:
    if args.sidecars:
        records = capture_sidecars(args.sidecars)
        print(f"{len(records)} records from sidecars under {args.sidecars}")
    else:
        if not available():
            print("Tesseract is required to record from fixtures.", file=sys.stderr)
            return 2
        print("recording fixture set (runs real OCR)...")
        records = capture_fixtures(args.out)

    write_records(args.out, records)
    print(f"wrote {len(records)} records -> {args.out}")
    return 0


def command_sweep(args: argparse.Namespace) -> int:
    records = read_records(args.records)
    scored = sum(1 for record in records if record.ground_truth is not None)
    with_vision = sum(1 for record in records if record.vision_text is not None)

    print(
        f"records: {len(records)}  with ground truth: {scored}  "
        f"with a vision response: {with_vision}"
    )
    print(f"engines: {', '.join(sorted(versions_in(records))) or 'unrecorded'}")
    if with_vision == 0:
        print(
            "\nNote: no vision responses recorded, so the §6 status thresholds are not being\n"
            "swept — only §5's bands are. Fabrication counts below reflect OCR text reaching\n"
            "'ok', not a model's transcription doing so."
        )

    candidates = grid()
    outcomes = sweep(records, candidates)
    print(f"\n{table(outcomes)}")

    # The escalation rate above is a property of this corpus, not of real traffic. A fixture
    # set is adversarial by construction — most of these pages were degraded deliberately —
    # so §4's cost constraint only means something over recorded sidecars. Reported, never
    # imposed by default.
    print(
        f"\n{len(records)} records, of which {sum(1 for r in records if r.ground_truth)} scored."
        " Escalation rates describe this corpus, which is\nweighted towards damaged pages on"
        " purpose; they are not a forecast of traffic."
    )

    current = evaluate(records, shipped())
    print("\nshipped operating point:")
    print(f"  {shipped().describe()}")
    print(
        f"  escalation {current.escalation_rate * 100:.1f}%  "
        f"fabrication {current.fabrication_rate * 100:.1f}%  wer {current.mean_wer:.3f}"
    )

    escalation_scored = scores_escalation(records)
    pool = judgeable(candidates, escalation_scored=escalation_scored)
    if not escalation_scored:
        print(
            f"\nRecommending over {len(pool)} of {len(candidates)} candidates. With no vision\n"
            "response recorded, an escalated page contributes its OCR text just as a flagged\n"
            "one does, so loosening the escalation clause looks free when only its saving was\n"
            "measured. Candidates looser than shipped on that axis stay in the table above and\n"
            "out of the recommendation."
        )

    chosen = best(sweep(records, pool), max_escalation_rate=args.max_escalation)
    if chosen is None:
        print(f"\nno candidate stays under the {args.max_escalation * 100:.0f}% escalation budget")
        return 1

    print(f"\nbest under a {args.max_escalation * 100:.0f}% escalation budget:")
    print(f"  {chosen.candidate.describe()}")
    print(
        f"  escalation {chosen.escalation_rate * 100:.1f}%  "
        f"fabrication {chosen.fabrication_rate * 100:.1f}%  wer {chosen.mean_wer:.3f}"
    )
    if chosen.candidate == shipped():
        print("\n  == the shipped point. The sweep confirms it rather than revising it.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    recorder = sub.add_parser("record", help="Capture calibration records.")
    recorder.add_argument("--out", type=Path, default=Path("data/calibration.ndjson"))
    recorder.add_argument(
        "--sidecars", type=Path, help="Record from production sidecars instead of fixtures."
    )
    recorder.set_defaults(handler=command_record)

    sweeper = sub.add_parser("sweep", help="Replay a record set across candidate thresholds.")
    sweeper.add_argument("records", type=Path)
    sweeper.add_argument(
        "--max-escalation",
        type=float,
        default=1.0,
        help=(
            "Escalation budget, as a fraction. §4 reports the escalation rate alongside the "
            "objective and leaves the constraint to the operator, so there is no budget "
            "unless you set one — and it is only meaningful over records replayed from real "
            "sidecars, since a fixture corpus is degraded on purpose."
        ),
    )
    sweeper.set_defaults(handler=command_sweep)

    args = parser.parse_args()
    return int(args.handler(args))


if __name__ == "__main__":
    sys.exit(main())
