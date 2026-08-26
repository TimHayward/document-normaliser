"""Calibration records — the inputs to a routing or status decision, captured for replay.

TEST_STRATEGY.md §4 step 2: "For each candidate threshold vector, replay routing and status
assignment from recorded PageSignals and OCR outputs (**no reprocessing needed; the sidecar
carries all inputs to the decision**)."

That parenthesis is the whole design. A sweep that re-ran OCR for every candidate threshold
would take hours and could only ever run against fixtures; one that replays from records
takes milliseconds and can run against real traffic, because a production sidecar already
carries the signals that drove each page.

A record is therefore everything a decision consumed and nothing it produced:

- ``signals`` — what PageRoute saw (PIPELINE.md §3).
- ``ocr_words`` — what OcrExtract saw, confidences included (§5).
- ``vision_text`` — what VisionExtract returned, when it ran (§6).
- ``ground_truth`` — what the page actually says, present only for generated fixtures.

Ground truth is what makes a *sweep* possible rather than merely a replay: without it you
can see which threshold changes a verdict, but not which verdict was right.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from pdfepub2md.extract.ocr import OcrResult, OcrWord
from pdfepub2md.schemas import PageSignals


@dataclass(frozen=True, slots=True)
class CalibrationRecord:
    """One page's decision inputs."""

    source: str
    """Fixture id, or a document identifier for a record captured from real traffic."""

    page: int
    signals: PageSignals
    ocr_words: tuple[tuple[str, float], ...] = ()
    """``(text, confidence)`` pairs, in reading order. Confidences are Tesseract's 0-100."""

    ground_truth: str | None = None
    """What the page says. Absent for records captured from real traffic, which is why the
    sweep reports coverage rather than assuming every record can score correctness."""

    vision_text: str | None = None
    """The transcription, when the page escalated and a response was recorded."""

    tool_versions: dict[str, str] = field(default_factory=dict)
    """§4's recalibration trigger keys on these: "any Tesseract, PyMuPDF or vision model
    version change reruns the sweep". A record that does not say which engine produced it
    cannot tell you whether a sweep is still valid."""

    def as_ocr_result(self) -> OcrResult:
        return OcrResult(
            words=tuple(OcrWord(text=text, confidence=confidence)
                        for text, confidence in self.ocr_words)
        )

    @property
    def ocr_text(self) -> str:
        return " ".join(text for text, _ in self.ocr_words if text.strip())

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "source": self.source,
            "page": self.page,
            "signals": self.signals.model_dump(mode="json"),
            "ocr_words": [list(pair) for pair in self.ocr_words],
        }
        if self.ground_truth is not None:
            payload["ground_truth"] = self.ground_truth
        if self.vision_text is not None:
            payload["vision_text"] = self.vision_text
        if self.tool_versions:
            payload["tool_versions"] = self.tool_versions
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> CalibrationRecord:
        return cls(
            source=str(payload["source"]),
            page=int(payload["page"]),  # type: ignore[arg-type]
            signals=PageSignals.model_validate(payload["signals"]),
            ocr_words=tuple(
                (str(pair[0]), float(pair[1])) for pair in payload.get("ocr_words", [])  # type: ignore[index,union-attr]
            ),
            ground_truth=payload.get("ground_truth"),  # type: ignore[arg-type]
            vision_text=payload.get("vision_text"),  # type: ignore[arg-type]
            tool_versions=dict(payload.get("tool_versions", {})),  # type: ignore[arg-type]
        )


def write_records(path: Path, records: list[CalibrationRecord]) -> Path:
    """Write a record set as newline-delimited JSON.

    NDJSON rather than one array so a long capture can be appended to incrementally and read
    back a line at a time — a sweep over real traffic is not bounded in advance.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(record.to_dict(), ensure_ascii=False, sort_keys=True) for record in records]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def read_records(path: Path) -> list[CalibrationRecord]:
    return [
        CalibrationRecord.from_dict(json.loads(line))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
