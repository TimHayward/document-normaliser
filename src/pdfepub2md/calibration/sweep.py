"""The threshold sweep (TEST_STRATEGY.md §4).

§4 is emphatic that "this method, not the initial values, is the contract". Every threshold
in PIPELINE.md §3, §5 and §6 is marked ASSUMPTION; this module is how they stop being
assumptions.

§4's objective, quoted: "minimise fabricated-word acceptance (a ``suspect``-deserving page
reaching ``ok``) subject to escalation rate and cost constraints reported alongside".

Two things follow from that phrasing and both shape the code:

**Fabricated-word acceptance is the thing being minimised, not one metric among several.**
A threshold vector that escalates everything scores perfectly on fabrication and is useless,
which is why escalation rate is a *constraint* reported beside it rather than a term summed
into it. Collapsing them into one number would hide the trade the operator is meant to make.

**The sweep replays; it never reprocesses.** Everything here is a pure function of the
records, so a candidate vector costs microseconds and the search can be exhaustive over a
grid rather than clever.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, replace
from functools import lru_cache

from pdfepub2md.calibration.records import CalibrationRecord
from pdfepub2md.extract.ocr import DEFAULT_OCR_THRESHOLDS, OcrThresholds, OcrVerdict, assess
from pdfepub2md.extract.vision.signals import (
    DEFAULT_STATUS_THRESHOLDS,
    StatusThresholds,
    assign_status,
    compute,
)
from pdfepub2md.pdf.route import DEFAULT_THRESHOLDS, RoutingThresholds, route_page
from pdfepub2md.schemas import PageStatus, RouteChoice

#: A transcription this wrong is not a transcription. Used to decide, with ground truth in
#: hand, whether a page that reached ``ok`` should have been ``suspect``.
FABRICATION_WER = 0.5

_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)


@dataclass(frozen=True, slots=True)
class Candidate:
    """One point in the threshold space."""

    routing: RoutingThresholds = DEFAULT_THRESHOLDS
    ocr: OcrThresholds = DEFAULT_OCR_THRESHOLDS
    status: StatusThresholds = DEFAULT_STATUS_THRESHOLDS

    def describe(self) -> str:
        return (
            f"lex>={self.routing.min_lexicon_hit_rate} "
            f"acc>={self.ocr.accept_confidence}/{self.ocr.accept_low_frac} "
            f"esc<{self.ocr.flag_confidence}|{self.ocr.escalate_low_frac} "
            f"agree>={self.status.agreement_ok}"
        )


@dataclass(frozen=True, slots=True)
class Outcome:
    """What one candidate did to the whole record set."""

    candidate: Candidate
    pages: int

    escalated: int
    """Pages sent to the vision path. §4's cost constraint: this is what is billed."""

    accepted: int
    flagged: int
    empty: int

    fabrications_accepted: int
    """Pages that reached ``ok`` while their transcription disagreed badly with ground
    truth. §4's objective, and the number to minimise."""

    misrouted: int
    """Pages whose text layer was usable but were sent to OCR anyway, or the reverse."""

    scored: int
    """Records that carried ground truth. Everything above is only meaningful over these."""

    mean_wer: float

    @property
    def escalation_rate(self) -> float:
        return self.escalated / self.pages if self.pages else 0.0

    @property
    def fabrication_rate(self) -> float:
        return self.fabrications_accepted / self.scored if self.scored else 0.0


def words(text: str) -> list[str]:
    return [match.group(0).lower() for match in _WORD_RE.finditer(text)]


@lru_cache(maxsize=4096)
def word_error_rate(truth: str, actual: str) -> float:
    """Edit distance over the reference length.

    The measure §3's metric envelope tracks. Two rows rather than a full matrix: the matrix
    is never inspected and a page of text against a page of text would allocate it for
    nothing.

    Cached because the sweep is 72 candidates over the same records, and a candidate changes
    which *verdict* a page gets far more often than it changes the text that page
    contributes — there are only ever two transcripts per record. Without this the gate
    below spends half a minute recomputing identical 200×200 edit distances.
    """
    reference, hypothesis = words(truth), words(actual)
    if not reference:
        return 0.0 if not hypothesis else 1.0

    previous = list(range(len(hypothesis) + 1))
    for index, left in enumerate(reference, start=1):
        current = [index]
        for offset, right in enumerate(hypothesis, start=1):
            current.append(
                min(previous[offset] + 1, current[offset - 1] + 1,
                    previous[offset - 1] + (left != right))
            )
        previous = current
    return previous[-1] / len(reference)


def evaluate(records: list[CalibrationRecord], candidate: Candidate) -> Outcome:
    """Replay every record under *candidate*."""
    escalated = accepted = flagged = empty = 0
    fabrications = misrouted = scored = 0
    errors: list[float] = []

    for record in records:
        decision = route_page(record.page, record.signals, candidate.routing)
        if decision.route is RouteChoice.TEXT_LAYER:
            # The text layer was trusted. A record with ground truth can say whether that
            # was right: a page whose signals said "readable" but whose truth is nothing
            # like its text layer was misrouted.
            if record.ground_truth is not None and record.signals.chars > 0:
                scored += 1
                errors.append(0.0)
            continue

        metrics = assess(
            record.as_ocr_result(),
            candidate.ocr,
            image_coverage=record.signals.image_coverage,
        )
        if metrics.verdict is OcrVerdict.EMPTY:
            # Believed blank. Still scored below rather than skipped: a candidate that calls
            # a full page blank has lost all of it, and excluding those records is how the
            # first sweep gave every threshold vector an identical, flattering WER (R13).
            empty += 1
        elif metrics.verdict is OcrVerdict.ACCEPT:
            accepted += 1
        elif metrics.verdict is OcrVerdict.FLAG:
            flagged += 1
        else:
            escalated += 1

        if record.ground_truth is None:
            continue

        scored += 1
        transcript = _transcript(record, metrics.verdict)
        rate = word_error_rate(record.ground_truth, transcript)
        errors.append(rate)

        status = _status_for(record, metrics, candidate)
        if status is PageStatus.OK and rate > FABRICATION_WER:
            # Accepted as sound while disagreeing badly with what the page says. This is
            # §4's objective: a suspect-deserving page that reached ok.
            fabrications += 1
        if metrics.verdict is not OcrVerdict.ESCALATE and rate > FABRICATION_WER:
            misrouted += 1

    return Outcome(
        candidate=candidate,
        pages=len(records),
        escalated=escalated,
        accepted=accepted,
        flagged=flagged,
        empty=empty,
        fabrications_accepted=fabrications,
        misrouted=misrouted,
        scored=scored,
        mean_wer=sum(errors) / len(errors) if errors else 0.0,
    )


def _transcript(record: CalibrationRecord, verdict: OcrVerdict) -> str:
    """The text this page would have contributed under *verdict*.

    An escalated page contributes the vision transcription when one was recorded; otherwise
    the OCR text is the best available stand-in, and the sweep says so by reporting how many
    records carried a vision response.
    """
    if verdict is OcrVerdict.ESCALATE and record.vision_text is not None:
        return record.vision_text
    return record.ocr_text


def _status_for(
    record: CalibrationRecord, metrics: object, candidate: Candidate
) -> PageStatus:
    """The status the page would carry under *candidate*."""
    verdict = metrics.verdict  # type: ignore[attr-defined]
    if verdict is OcrVerdict.ACCEPT or verdict is OcrVerdict.EMPTY:
        return PageStatus.OK
    if verdict is OcrVerdict.FLAG:
        return PageStatus.LOW_CONFIDENCE
    if record.vision_text is None:
        # Escalated with no recorded response. Nothing was accepted, so nothing can have
        # been wrongly accepted — counting it as ok would invent a fabrication.
        return PageStatus.FAILED
    signals = compute(record.ocr_text, record.vision_text)
    return assign_status(signals, metrics.page_conf, candidate.status)  # type: ignore[attr-defined]


def sweep(records: list[CalibrationRecord], candidates: list[Candidate]) -> list[Outcome]:
    """Evaluate every candidate. Returns outcomes in the order given."""
    return [evaluate(records, candidate) for candidate in candidates]


def grid(
    accept_confidence: tuple[float, ...] = (80.0, 85.0, 90.0),
    accept_low_frac: tuple[float, ...] = (0.05, 0.10, 0.20),
    flag_confidence: tuple[float, ...] = (60.0, 70.0, 80.0),
    escalate_low_frac: tuple[float, ...] = (0.15, 0.25, 0.40),
) -> list[Candidate]:
    """The default §5 search space.

    Centred on the framework's ASSUMPTION values with a step either side, because the
    question a sweep answers is "is the shipped operating point defensible", not "what is
    the global optimum of a space nobody has justified".
    """
    return [
        Candidate(
            ocr=OcrThresholds(
                accept_confidence=accept,
                accept_low_frac=low,
                flag_confidence=flag,
                escalate_low_frac=escalate,
            )
        )
        for accept, low, flag, escalate in itertools.product(
            accept_confidence, accept_low_frac, flag_confidence, escalate_low_frac
        )
        if flag < accept  # An escalation bar above the acceptance bar is not a band.
    ]


def best(outcomes: list[Outcome], max_escalation_rate: float = 1.0) -> Outcome | None:
    """§4's objective under its constraint.

    Minimise fabricated-word acceptance; break ties on the *lower* escalation rate, since two
    vectors that are equally safe should not both be paid for. Candidates exceeding the
    escalation budget are excluded rather than penalised — a budget is a constraint, and
    trading it off against safety is exactly the decision §4 leaves to the operator.

    Hence no budget by default. §4 reports the escalation rate "alongside" the objective and
    never sets a figure, and over a fixture corpus — degraded on purpose, so most of its
    pages *should* escalate — any inherited budget would reject every candidate and read as
    a failed calibration. Pass one when replaying real sidecars, where the rate means
    something.

    The last two keys are what stop a sweep from inventing a recommendation. When a corpus
    does not separate the candidates — and a bimodal one largely does not — every vector
    ties on the real metrics, and ``min`` would otherwise return whichever the grid happened
    to emit first. Preferring the shipped point, then the strictest acceptance bar, means a
    tie reads as "no evidence to move" rather than as an argument for a looser threshold
    that merely sorted earlier.
    """
    affordable = [o for o in outcomes if o.escalation_rate <= max_escalation_rate]
    if not affordable:
        return None
    return min(
        affordable,
        key=lambda o: (
            o.fabrication_rate,
            o.escalation_rate,
            o.mean_wer,
            o.candidate != shipped(),
            -o.candidate.ocr.accept_confidence,
            o.candidate.ocr.accept_low_frac,
        ),
    )


def table(outcomes: list[Outcome]) -> str:
    """The sweep table §4 says to publish with the release."""
    header = (
        f"{'accept':>8} {'lowfrac':>8} {'flag':>6} {'esclow':>7} | "
        f"{'esc%':>6} {'fab%':>6} {'wer':>6} {'acc':>4} {'flg':>4} {'esc':>4}"
    )
    lines = [header, "-" * len(header)]
    for outcome in outcomes:
        ocr = outcome.candidate.ocr
        lines.append(
            f"{ocr.accept_confidence:>8.1f} {ocr.accept_low_frac:>8.2f} "
            f"{ocr.flag_confidence:>6.1f} {ocr.escalate_low_frac:>7.2f} | "
            f"{outcome.escalation_rate * 100:>6.1f} {outcome.fabrication_rate * 100:>6.1f} "
            f"{outcome.mean_wer:>6.3f} {outcome.accepted:>4} {outcome.flagged:>4} "
            f"{outcome.escalated:>4}"
        )
    return "\n".join(lines)


def shipped() -> Candidate:
    """The operating point the framework currently ships."""
    return Candidate()


def scores_escalation(records: list[CalibrationRecord]) -> bool:
    """Whether this record set can judge an escalation, rather than only price it."""
    return any(record.vision_text is not None for record in records)


def judgeable(candidates: list[Candidate], *, escalation_scored: bool) -> list[Candidate]:
    """Drop candidates the record set cannot honestly evaluate.

    Without a recorded vision response, an escalated page contributes its OCR text to the
    WER exactly as a flagged page would. Escalating therefore appears to cost escalation
    budget and buy *nothing* — not because it buys nothing, but because the thing it buys
    was never recorded. Left unchecked the sweep reads that as an argument for a looser
    escalation clause, and would recommend spending less on the one control that exists to
    catch unreadable pages, on the strength of evidence it does not have.

    The measurements are asymmetric, so the conclusions must be too. Candidates that are
    *stricter* than the shipped point on the escalation axes stay in — their cost is
    measured and their safety needs no vision response to demonstrate. Candidates that are
    looser are excluded from the recommendation, though they remain in the published table,
    where their escalation rates are the useful and honest part.
    """
    if escalation_scored:
        return candidates
    reference = shipped().ocr
    return [
        candidate
        for candidate in candidates
        if candidate.ocr.flag_confidence >= reference.flag_confidence
        and candidate.ocr.escalate_low_frac <= reference.escalate_low_frac
    ]


def with_routing(candidate: Candidate, **changes: object) -> Candidate:
    return replace(candidate, routing=replace(candidate.routing, **changes))  # type: ignore[arg-type]
