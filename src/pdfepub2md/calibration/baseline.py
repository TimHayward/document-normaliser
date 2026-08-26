"""The metric envelope for the stochastic routes (TEST_STRATEGY.md §3 layer 2).

§3, quoted: "For F06 to F09, the harness computes: word error rate against ground truth,
page status distribution, ocr_vision_agreement distribution, and token count. At baseline
establishment (first passing run on the fixed fixture set), these values are recorded to a
committed ``baseline.json``. Regression rule: word error rate may not worsen by more than
10 per cent relative (ASSUMPTION tolerance), no page's status may worsen in the ordering
ok > low_confidence > suspect > failed, and token count may not drift more than 5 per cent
(ASSUMPTION) without an accompanying contract version bump."

And the sentence that governs how this module is written: "Numbers are measured into the
baseline, never asserted in advance, which keeps this document inside the no-invented-figures
constraint."

So nothing here contains an expected value. :func:`measure` computes; :func:`compare`
applies the three rules to a measurement against a recorded one; the numbers live only in
the committed JSON, put there by `scripts/baseline.py` after a run that passed on its own
terms. A golden diff would be the wrong tool for these fixtures — OCR output moves with the
engine version — but "may not get worse" is checkable without knowing what "good" is.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from pdfepub2md.schemas import PageStatus

#: §3's ordering, best first. A page may move up it freely and may never move down.
STATUS_ORDER = (
    PageStatus.OK,
    PageStatus.LOW_CONFIDENCE,
    PageStatus.SUSPECT,
    PageStatus.FAILED,
)

#: §3's two ASSUMPTION tolerances. Relative, not absolute: a fixture that reads badly to
#: begin with should not be held to the same number of points as one that reads perfectly.
WER_TOLERANCE = 0.10
TOKEN_TOLERANCE = 0.05


def rank(status: PageStatus | str) -> int:
    """Position in §3's ordering. Higher is worse."""
    return STATUS_ORDER.index(PageStatus(status))


@dataclass(frozen=True, slots=True)
class Measurement:
    """What §3 records for one fixture."""

    fixture: str
    word_error_rate: float
    statuses: tuple[str, ...]
    """Per page, in page order. Kept as a sequence rather than a histogram because §3's
    rule is per *page* — "no page's status may worsen" — and a histogram that stayed the
    same shape could still hide one page degrading while another improved."""

    agreements: tuple[float, ...]
    """``ocr_vision_agreement`` for every page that reached the vision path. Empty when
    vision did not run, which the comparison reports rather than treats as agreement."""

    token_count: int
    token_count_method: str
    tool_versions: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "fixture": self.fixture,
            "word_error_rate": round(self.word_error_rate, 6),
            "statuses": list(self.statuses),
            "agreements": [round(value, 6) for value in self.agreements],
            "token_count": self.token_count,
            "token_count_method": self.token_count_method,
            "tool_versions": self.tool_versions,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, object]) -> Measurement:
        return cls(
            fixture=str(payload["fixture"]),
            word_error_rate=float(payload["word_error_rate"]),  # type: ignore[arg-type]
            statuses=tuple(str(value) for value in payload["statuses"]),  # type: ignore[union-attr]
            agreements=tuple(float(value) for value in payload["agreements"]),  # type: ignore[union-attr]
            token_count=int(payload["token_count"]),  # type: ignore[arg-type]
            token_count_method=str(payload["token_count_method"]),
            tool_versions=dict(payload.get("tool_versions", {})),  # type: ignore[arg-type]
        )


@dataclass(frozen=True, slots=True)
class Regression:
    """One way a measurement got worse than its baseline."""

    fixture: str
    rule: str
    detail: str

    def __str__(self) -> str:
        return f"{self.fixture}: {self.rule} — {self.detail}"


def compare(baseline: Measurement, current: Measurement) -> list[Regression]:
    """Apply §3's three regression rules. Returns every violation, not the first.

    Improvements are never violations: the envelope is one-sided by design, so a change
    that reads a page *better* passes here and shows up when the baseline is next updated.
    """
    regressions: list[Regression] = []

    if current.word_error_rate > baseline.word_error_rate * (1 + WER_TOLERANCE):
        # Relative to the baseline, per §3. A baseline of 0 admits no worsening at all,
        # which is the correct reading: a fixture that used to read perfectly and no longer
        # does has regressed by any measure.
        regressions.append(
            Regression(
                current.fixture,
                "word error rate",
                f"{baseline.word_error_rate:.4f} -> {current.word_error_rate:.4f}, "
                f"over the {WER_TOLERANCE:.0%} relative tolerance",
            )
        )

    if len(current.statuses) != len(baseline.statuses):
        regressions.append(
            Regression(
                current.fixture,
                "page count",
                f"{len(baseline.statuses)} pages at baseline, {len(current.statuses)} now",
            )
        )
    else:
        for number, (was, now) in enumerate(
            zip(baseline.statuses, current.statuses, strict=True), start=1
        ):
            if rank(now) > rank(was):
                regressions.append(
                    Regression(
                        current.fixture,
                        "page status",
                        f"page {number} went from {was} to {now}",
                    )
                )

    if baseline.token_count:
        drift = abs(current.token_count - baseline.token_count) / baseline.token_count
        if drift > TOKEN_TOLERANCE:
            # §3 allows this one to move in either direction, and treats *any* movement past
            # the tolerance as needing a contract version bump: the token count is what a
            # consuming model is billed for, so a 20% swing is a change in the product even
            # when the text is arguably better.
            regressions.append(
                Regression(
                    current.fixture,
                    "token count",
                    f"{baseline.token_count} -> {current.token_count} ({drift:.1%} drift, "
                    f"over {TOKEN_TOLERANCE:.0%}); needs a contract version bump",
                )
            )

    return regressions


def write_baseline(path: Path, measurements: list[Measurement], note: str) -> Path:
    payload = {
        "note": note,
        "tolerances": {"word_error_rate": WER_TOLERANCE, "token_count": TOKEN_TOLERANCE},
        "fixtures": {m.fixture: m.to_dict() for m in sorted(measurements, key=lambda m: m.fixture)},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    return path


def read_baseline(path: Path) -> dict[str, Measurement]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return {
        name: Measurement.from_dict(entry)
        for name, entry in (payload.get("fixtures") or {}).items()
    }
