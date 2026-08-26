"""Diagnose what the pipeline makes of a real PDF.

    uv run python scripts/inspect_pdf.py mydoc.pdf
    uv run python scripts/inspect_pdf.py mydoc.pdf --markdown
    uv run python scripts/inspect_pdf.py mydoc.pdf --no-wordlist --all

``pdfepub2md convert`` is a poor instrument for manual testing right now: M1 has no OCR
route, so any file containing a scanned page raises ``UnsupportedRoute``, exits 2 and
writes nothing — discarding the routing decisions, which are the interesting part. This
script reports first and converts second, so a refusal still leaves you with the full
picture of what was decided and why.

A scanned or non-English PDF producing a routing table plus a refusal is a *useful*
result, not a failure.

Developer tooling, deliberately outside the shipped CLI: it prints freely without becoming
an interface the framework documents have to specify.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from pdfepub2md import APPLICATION
from pdfepub2md.cli import WARNING_HELP
from pdfepub2md.contract import check_document
from pdfepub2md.convert import UnsupportedRoute, convert_pdf
from pdfepub2md.extract.tesseract import TesseractEngine, available
from pdfepub2md.extract.vision import DEFAULT_VISION_MODEL, AnthropicVisionClient
from pdfepub2md.pdf.inventory import PdfInventory, inventory_for_path
from pdfepub2md.pdf.pymupdf_reader import PyMuPdfReader
from pdfepub2md.pdf.route import DEFAULT_THRESHOLDS, RoutingThresholds
from pdfepub2md.pdf.signals import Lexicon, default_lexicon
from pdfepub2md.schemas import RouteChoice, RouteDecision
from pdfepub2md.store import Storage

#: Plain-English gloss for each PIPELINE.md §3 rule. ``rule_fired: 3`` is meaningless
#: without knowing it means the text came out but did not look like words.
RULE_GLOSS = {
    1: "too little text to be a text layer",
    2: "replacement characters: undecodable text layer",
    3: "text extracted but not recognisable as words",
    4: "page is almost entirely image",
    5: "usable text layer",
}

EXIT_OK = 0
EXIT_CONTRACT_VIOLATION = 1
EXIT_REFUSED = 2


def rule(title: str) -> None:
    print(f"\n{title}\n{'-' * len(title)}")


def describe_lexicon(args: argparse.Namespace, lexicon: Lexicon) -> str:
    """State which vocabulary judged the file.

    Worth a line of its own: the routing table is only trustworthy if you know what rule 3
    was checking against, and a wrong or absent vocabulary changes every verdict in it.
    """
    if args.no_wordlist:
        return "rule 3 DISABLED (--no-wordlist); no page can route on vocabulary"
    if args.wordlist:
        return f"supplied: {args.wordlist} ({len(lexicon.wordlist):,} entries)"
    return f"bundled en.txt ({len(lexicon.wordlist):,} entries, SCOWL — see RISKS.md R8)"


def report_document(path: Path, inventory: PdfInventory, lexicon_line: str) -> None:
    rule("Document")
    print(f"  file       {path.name}  ({path.stat().st_size:,} bytes)")
    print(f"  pages      {inventory.page_count}")
    print(f"  title      {inventory.title or '(none declared in metadata)'}")
    print(f"  lexicon    {lexicon_line}")
    print(f"  ocr        {'tesseract available' if available() else 'NOT INSTALLED'}")


def notable(decision: RouteDecision) -> bool:
    """Whether a page is worth printing when the document is too big to list in full."""
    return decision.route is not RouteChoice.TEXT_LAYER


def report_routing(inventory: PdfInventory, max_rows: int, show_all: bool) -> None:
    rule("Routing")
    decisions = list(inventory.routes)
    listed = decisions if show_all or len(decisions) <= max_rows else [
        decision for decision in decisions if notable(decision)
    ]

    if not listed:
        print("  every page routed text_layer by rule 5; nothing notable to list")
    else:
        print(
            f"  {'page':>5}  {'route':<10} {'rule':>4}  {'chars':>6} "
            f"{'repl':>5} {'lex':>5} {'img':>5}  why"
        )
        for decision in listed:
            signals = decision.signals
            print(
                f"  {decision.page:>5}  {decision.route.value:<10} {decision.rule_fired:>4}  "
                f"{signals.chars:>6} {signals.replacement_ratio:>5.2f} "
                f"{signals.lexicon_hit_rate:>5.2f} {signals.image_coverage:>5.2f}  "
                f"{RULE_GLOSS[decision.rule_fired]}"
            )
        if len(listed) < len(decisions):
            hidden = len(decisions) - len(listed)
            print(f"  … {hidden} page(s) routed text_layer by rule 5, not listed (--all to show)")

    rule("Summary")
    for route in (RouteChoice.TEXT_LAYER, RouteChoice.OCR):
        pages = [decision for decision in decisions if decision.route is route]
        if not pages:
            continue
        print(f"  {route.value:<10} {len(pages):>4} page(s)")
        by_rule: dict[int, int] = {}
        for decision in pages:
            by_rule[decision.rule_fired] = by_rule.get(decision.rule_fired, 0) + 1
        for fired in sorted(by_rule):
            print(f"      rule {fired}  {by_rule[fired]:>4}  {RULE_GLOSS[fired]}")


def report_warnings(warnings: tuple[str, ...]) -> None:
    rule("Warnings")
    if not warnings:
        print("  none")
        return
    for warning in warnings:
        print(f"  {warning}")
        detail = WARNING_HELP.get(warning)
        if detail:
            print(f"      {detail}")


def report_conversion(
    args: argparse.Namespace, lexicon: Lexicon, thresholds: RoutingThresholds
) -> int:
    rule("Conversion")
    storage = Storage(args.data_dir).ensure()
    engine = TesseractEngine() if available() else None
    vision = None if args.no_vision else AnthropicVisionClient(model=args.vision_model)
    try:
        result = convert_pdf(
            PyMuPdfReader(),
            storage,
            args.pdf,
            password=args.password,
            lexicon=lexicon,
            thresholds=thresholds,
            ocr_engine=engine,
            vision_client=vision,
        )
    except UnsupportedRoute as error:
        print(f"  REFUSED — {error}")
        print("\n  Not a bug: the OCR route lands in M2 (WP07). The routing table above")
        print("  still shows what the pipeline decided about every page.")
        return EXIT_REFUSED

    document = result.document
    print(f"  output     {result.output_path}")
    print(f"  sha256     {result.file_sha256}")
    print(f"  size       {len(document.markdown.encode('utf-8')):,} bytes")
    print(f"  headings   {len(document.structural_map)} (including the document H1)")
    if result.sidecar_path is not None:
        counted = result.sidecar.token_count if result.sidecar else 0
        method = result.sidecar.token_count_method if result.sidecar else "?"
        print(f"  sidecar    {result.sidecar_path}")
        print(f"  tokens     {counted:,} ({method})")
    else:
        print("  sidecar    none written — every unit was ok (PIPELINE.md §10)")

    rule("Contract check")
    violations = check_document(document.markdown)
    if not violations:
        print("  conformant — passes every OUTPUT_CONTRACT.md rule the validator checks")
    else:
        for violation in violations:
            print(f"  {violation}")

    if args.markdown:
        rule("Markdown")
        print(document.markdown)

    return EXIT_CONTRACT_VIOLATION if violations else EXIT_OK


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("pdf", type=Path, help="PDF to inspect.")
    parser.add_argument("--password", help="Password for an encrypted PDF.")
    parser.add_argument("--wordlist", type=Path, help="Replace the bundled English wordlist.")
    parser.add_argument(
        "--no-wordlist",
        action="store_true",
        help="Disable routing rule 3 rather than emptying the vocabulary (RISKS.md R8).",
    )
    parser.add_argument("--markdown", action="store_true", help="Print the emitted Markdown.")
    parser.add_argument(
        "--all", action="store_true", help="List every page, not just notable ones."
    )
    parser.add_argument("--max-rows", type=int, default=60, help="Full-table cutoff (default 60).")
    parser.add_argument(
        "--data-dir",
        "-d",
        type=Path,
        default=Path("data"),
        help="Storage root, matching the -d of 'pdfepub2md convert'.",
    )
    parser.add_argument("--no-convert", action="store_true", help="Report only; write nothing.")
    parser.add_argument(
        "--no-vision",
        action="store_true",
        help="Zero egress: escalating pages fail rather than reaching the network.",
    )
    parser.add_argument(
        "--vision-model",
        default=DEFAULT_VISION_MODEL,
        help="Model id for the vision path; the endpoint comes from ANTHROPIC_BASE_URL.",
    )
    args = parser.parse_args()

    if not args.pdf.is_file():
        parser.error(f"no such file: {args.pdf}")

    lexicon = Lexicon.from_wordlist_file(args.wordlist) if args.wordlist else default_lexicon()
    thresholds = (
        replace(DEFAULT_THRESHOLDS, min_lexicon_hit_rate=None)
        if args.no_wordlist
        else DEFAULT_THRESHOLDS
    )

    print(f"{APPLICATION} — inspecting {args.pdf}")

    reader = PyMuPdfReader()
    try:
        inventory = inventory_for_path(reader, args.pdf, args.password, thresholds, lexicon)
    except Exception as error:  # noqa: BLE001 - report the failure, do not traceback at a user
        print(f"\ncould not read the file: {type(error).__name__}: {error}")
        return EXIT_REFUSED

    report_document(args.pdf, inventory, describe_lexicon(args, lexicon))
    report_routing(inventory, args.max_rows, args.all)
    report_warnings(inventory.warnings)

    if args.no_convert:
        rule("Conversion")
        print("  skipped (--no-convert); nothing written")
        return EXIT_OK

    return report_conversion(args, lexicon, thresholds)


if __name__ == "__main__":
    sys.exit(main())
