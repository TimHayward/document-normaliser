"""Build the vendored routing wordlist from a SCOWL release.

The asset at ``src/pdfepub2md/assets/wordlists/en.txt`` is committed, so this script is
not run during a build. It exists so the asset's provenance is reproducible rather than
being a blob nobody can re-derive — the same reason TEST_STRATEGY.md §1 commits fixture
generators beside their fixtures.

Usage::

    curl -sSLO https://downloads.sourceforge.net/project/wordlist/SCOWL/2020.12.07/scowl-2020.12.07.zip
    # verify: md5 dc991f30f95946f937a1699a24930356
    unzip scowl-2020.12.07.zip -d scowl
    uv run python scripts/build_wordlist.py --scowl scowl --size 60

Licence: SCOWL permits use, copying, modification, distribution and sale without fee,
with attribution. Its UKACD component additionally requires its notice be reproduced
verbatim, so this script copies the whole upstream ``Copyright`` file to ``en.COPYRIGHT``
rather than summarising it. See RISKS.md R8.
"""

from __future__ import annotations

import argparse
import re
import unicodedata
from pathlib import Path

#: SCOWL size levels, ascending. A "size N" list is the union of every level <= N.
LEVELS = (10, 20, 35, 40, 50, 55, 60, 70, 80, 95)

#: Spelling variants to include. British and American are both included because this is a
#: recall instrument, not a spellchecker: a document may use either, and failing to
#: recognise "colour" would push a perfectly good page towards OCR. A garbled token
#: colliding with a real word is vanishingly unlikely, so false accepts cost nothing.
DIALECTS = ("english", "american", "british")

#: Categories. Proper names and capitalised forms are included because prose is full of
#: them and the tokeniser lowercases before lookup, so they raise recall on exactly the
#: pages — title pages, bibliographies — that are already the weakest case.
CATEGORIES = ("words", "upper", "proper-names")

#: SCOWL word lists are ISO-8859-1; the documentation is UTF-8. Decoding as UTF-8 would
#: mangle accented loanwords ("café", "naïve") into replacement characters, which would
#: then be unmatchable.
SCOWL_ENCODING = "iso-8859-1"

#: Must match the routing tokeniser in pdf/signals.py: alphabetic, length >= 3. Entries
#: that cannot possibly be produced by it — possessives, abbreviations with periods,
#: two-letter words — are dropped, because carrying them would inflate the asset without
#: ever matching a token.
ENTRY_RE = re.compile(r"^[^\W\d_]{3,}$")


def build(scowl: Path, size: int) -> list[str]:
    """Collect, normalise and deduplicate every qualifying entry up to *size*."""
    final = scowl / "final"
    if not final.is_dir():
        raise SystemExit(f"no final/ directory under {scowl}; is this a SCOWL release?")

    words: set[str] = set()
    for level in (level for level in LEVELS if level <= size):
        for dialect in DIALECTS:
            for category in CATEGORIES:
                path = final / f"{dialect}-{category}.{level}"
                if not path.exists():
                    continue
                for line in path.read_text(encoding=SCOWL_ENCODING).splitlines():
                    entry = unicodedata.normalize("NFC", line.strip()).lower()
                    if ENTRY_RE.match(entry):
                        words.add(entry)
    return sorted(words)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scowl", type=Path, required=True, help="Extracted SCOWL release.")
    parser.add_argument("--size", type=int, default=60, choices=LEVELS, help="SCOWL size level.")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("src/pdfepub2md/assets/wordlists/en.txt"),
        help="Destination word list.",
    )
    args = parser.parse_args()

    words = build(args.scowl, args.size)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("\n".join(words) + "\n", encoding="utf-8", newline="\n")

    copyright_source = args.scowl / "Copyright"
    copyright_target = args.out.with_suffix(".COPYRIGHT")
    copyright_target.write_text(
        copyright_source.read_text(encoding="utf-8"), encoding="utf-8", newline="\n"
    )

    version = (args.scowl / "VERSION").read_text(encoding="utf-8").strip()
    print(f"SCOWL {version} size {args.size}: {len(words)} entries -> {args.out}")
    print(f"licence notice -> {copyright_target}")


if __name__ == "__main__":
    main()
