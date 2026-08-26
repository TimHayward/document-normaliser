"""Capturing calibration records (TEST_STRATEGY.md §4 step 1).

The expensive half of calibration, run once: open each document, compute its signals, and
OCR every page that routes away from the text layer. Everything after this is replay.

Two sources, deliberately sharing a record format:

- **Fixtures**, which carry exact ground truth because they were generated. §4 builds its
  calibration set from "F06, F07 variants swept across noise, blur, skew and dpi parameters
  ... each with exact ground truth".
- **Real traffic**, via the sidecars a production run already writes. §4 wants the sweep to
  "replay routing and status assignment ... against real traffic from sidecar data", and a
  sidecar carries every signal that drove each page. Those records have no ground truth, so
  they inform escalation rate and cost but cannot score correctness — which the sweep
  reports rather than papers over.
"""

from __future__ import annotations

import json
from pathlib import Path

from pdfepub2md.calibration.records import CalibrationRecord
from pdfepub2md.extract.ocr import RENDER_DPI, OcrEngine
from pdfepub2md.pdf.inventory import take_inventory
from pdfepub2md.pdf.reader import PdfReader
from pdfepub2md.schemas import PageSignals, RouteChoice


def record_pdf(
    reader: PdfReader,
    engine: OcrEngine,
    path: Path,
    source: str,
    ground_truth: list[str] | None = None,
) -> list[CalibrationRecord]:
    """Capture one document's decision inputs.

    OCR runs on every page routed away from the text layer — including pages a *current*
    threshold would merely flag, because the sweep varies those thresholds and a record
    captured only for today's escalations could not evaluate tomorrow's.
    """
    versions = {"pymupdf": str(getattr(reader, "library_version", "")),
                "tesseract": str(getattr(engine, "tool_version", ""))}

    doc = reader.open(path)
    try:
        inventory = take_inventory(reader, doc)
        records = []
        for number in range(1, inventory.page_count + 1):
            decision = inventory.route_for(number)
            ocr_words: tuple[tuple[str, float], ...] = ()
            if decision.route is RouteChoice.OCR:
                image = reader.render_png(doc, number, dpi=RENDER_DPI)
                result = engine.recognise(image)
                ocr_words = tuple((word.text, word.confidence) for word in result.words)

            truth = None
            if ground_truth is not None and number <= len(ground_truth):
                truth = ground_truth[number - 1]

            records.append(
                CalibrationRecord(
                    source=source,
                    page=number,
                    signals=inventory.signals[number - 1],
                    ocr_words=ocr_words,
                    ground_truth=truth,
                    tool_versions={k: v for k, v in versions.items() if v},
                )
            )
        return records
    finally:
        reader.close(doc)


def from_sidecar(path: Path, source: str | None = None) -> list[CalibrationRecord]:
    """Records from a production sidecar.

    METADATA_SCHEMA.md §2 states the purpose plainly: signals are stored "precisely so
    threshold recalibration can replay decisions offline against real traffic without
    reprocessing files". This is that replay.

    No OCR words and no ground truth: a sidecar carries the signals that drove routing but
    not the engine's word-level output, and nobody knows what a real page said. Such records
    still measure how a candidate would change the *routing* mix, which is the cost question.
    """
    payload = json.loads(path.read_text(encoding="utf-8"))
    name = source or str(payload.get("source_filename", path.stem))
    versions = {k: str(v) for k, v in (payload.get("tool_versions") or {}).items()}

    records = []
    for entry in payload.get("pages") or []:
        records.append(
            CalibrationRecord(
                source=name,
                page=int(entry["page"]),
                signals=PageSignals.model_validate(entry["signals"]),
                tool_versions=versions,
            )
        )
    return records


def versions_in(records: list[CalibrationRecord]) -> set[str]:
    """Every tool version present across a record set.

    §4's recalibration trigger keys on these. More than one Tesseract version in a set means
    the sweep is comparing decisions taken by different engines, and its conclusions do not
    describe either of them.
    """
    seen = set()
    for record in records:
        for tool, version in record.tool_versions.items():
            seen.add(f"{tool}={version}")
    return seen
