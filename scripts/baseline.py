"""Establish or re-establish the §3 metric envelope.

    uv run python scripts/baseline.py            # measure and report against the committed file
    uv run python scripts/baseline.py --update   # rewrite tests/baseline.json

Runs real OCR over every scanned fixture, so it takes minutes rather than seconds.

TEST_STRATEGY.md §3 calls the first run "baseline establishment", and §4 names the trigger
for redoing it: "any Tesseract, PyMuPDF or vision model version change reruns the sweep".
The same applies here — the recorded numbers describe a specific engine, and comparing this
Tesseract's output to a number produced by a different one measures the upgrade rather than
the code. The tool versions are written into the file so that mismatch is visible.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.metrics import FIXTURES, NOTE, measure  # noqa: E402

from pdfepub2md.calibration import compare, read_baseline, write_baseline  # noqa: E402
from pdfepub2md.extract.tesseract import available  # noqa: E402

BASELINE = Path(__file__).resolve().parents[1] / "tests" / "baseline.json"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true", help="Rewrite the baseline file.")
    args = parser.parse_args()

    if not available():
        print("Tesseract is required to measure the baseline.", file=sys.stderr)
        return 2

    print(f"measuring {len(FIXTURES)} fixtures with real OCR...")
    measurements = []
    for name in sorted(FIXTURES):
        with tempfile.TemporaryDirectory() as scratch:
            measurement = measure(name, Path(scratch))
        measurements.append(measurement)
        statuses = ", ".join(sorted(set(measurement.statuses)))
        print(
            f"  {name:10} wer {measurement.word_error_rate:.4f}  "
            f"tokens {measurement.token_count:>6}  "
            f"pages {len(measurement.statuses)} ({statuses})"
        )

    if args.update:
        write_baseline(BASELINE, measurements, NOTE)
        print(f"\nwrote {BASELINE}")
        return 0

    if not BASELINE.exists():
        print(f"\nno baseline at {BASELINE}; re-run with --update to establish one")
        return 1

    recorded = read_baseline(BASELINE)
    regressions = []
    for measurement in measurements:
        if measurement.fixture not in recorded:
            print(f"\n{measurement.fixture} is not in the baseline; --update to add it")
            return 1
        regressions.extend(compare(recorded[measurement.fixture], measurement))

    if regressions:
        print(f"\n{len(regressions)} regressions:")
        for regression in regressions:
            print(f"  {regression}")
        return 1

    print("\nwithin the envelope")
    return 0


if __name__ == "__main__":
    sys.exit(main())
