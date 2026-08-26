"""Regenerate the golden outputs for TEST_STRATEGY.md §3 layer 1.

    uv run python scripts/golden.py            # report which goldens would change
    uv run python scripts/golden.py --update   # rewrite them

Kept as a script rather than a pytest flag so that regenerating is never something that
happens as a side effect of running the suite. A golden file's value is that changing it is
a deliberate, reviewable act; a `--update` that lives inside the test run gets typed
reflexively the moment a test goes red.
"""

from __future__ import annotations

import argparse
import difflib
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.test_golden import DETERMINISTIC, GOLDEN, convert  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true", help="Rewrite the golden files.")
    args = parser.parse_args()

    GOLDEN.mkdir(parents=True, exist_ok=True)
    changed = []

    for identifier in sorted(DETERMINISTIC):
        with tempfile.TemporaryDirectory() as scratch:
            produced = convert(identifier, Path(scratch))

        path = GOLDEN / f"{identifier}.md"
        existing = path.read_text(encoding="utf-8") if path.exists() else None
        if existing == produced:
            print(f"  {identifier}: unchanged")
            continue

        changed.append(identifier)
        if existing is None:
            print(f"  {identifier}: NEW ({len(produced)} bytes)")
        else:
            diff = difflib.unified_diff(
                existing.splitlines(), produced.splitlines(), "golden", "produced", lineterm=""
            )
            print(f"  {identifier}: CHANGED")
            for line in list(diff)[:40]:
                print(f"    {line}")

        if args.update:
            path.write_text(produced, encoding="utf-8", newline="\n")

    if not changed:
        print("\nall goldens current")
        return 0
    if args.update:
        print(f"\nrewrote {len(changed)}: {', '.join(changed)}")
        return 0
    print(f"\n{len(changed)} would change: {', '.join(changed)}  (re-run with --update)")
    return 1


if __name__ == "__main__":
    sys.exit(main())
