"""The stage runner: idempotency and retry classification.

TEST_STRATEGY.md §2 names the duplicate-delivery case "the idempotency contract test".
"""

from __future__ import annotations

import pytest

from pdfepub2md.pipeline import (
    DeterministicError,
    RetryPolicy,
    TransientError,
    model_codec,
    run_stage,
)
from pdfepub2md.schemas import PageSignals, Route, RouteChoice, RouteDecision
from pdfepub2md.store import StageKey, Storage, Workspace

SHA = "b" * 64


@pytest.fixture
def workspace(storage: Storage) -> Workspace:
    return Workspace(storage)


def key(stage: str = "demo", tool_version: str = "v1") -> StageKey:
    return StageKey(SHA, 1, stage, tool_version)


class Counter:
    """A compute function that records how often it actually ran."""

    def __init__(self, value: object = "result", raises: Exception | None = None) -> None:
        self.calls = 0
        self._value = value
        self._raises = raises

    def __call__(self) -> object:
        self.calls += 1
        if self._raises is not None:
            raise self._raises
        return self._value


# --- idempotency --------------------------------------------------------------------


def test_a_stage_runs_once_and_stores_its_output(workspace: Workspace) -> None:
    compute = Counter()
    assert run_stage(workspace, key(), compute) == "result"
    assert compute.calls == 1


def test_duplicate_delivery_does_not_re_execute_the_stage(workspace: Workspace) -> None:
    """The idempotency contract. At-least-once delivery makes duplicates normal, not
    exceptional, so a second run must return the stored output untouched."""
    first = Counter()
    run_stage(workspace, key(), first)

    second = Counter(value="recomputed")
    assert run_stage(workspace, key(), second) == "result"
    assert second.calls == 0, "compute ran again on a key that already had output"


def test_duplicate_delivery_leaves_the_stored_output_untouched(workspace: Workspace) -> None:
    """TEST_STRATEGY.md §2 verifies this by stage output mtimes; the stronger check is
    that the bytes never change."""
    run_stage(workspace, key(), Counter())
    path = workspace.path_for(key())
    before = path.read_bytes()

    run_stage(workspace, key(), Counter(value="recomputed"))
    assert path.read_bytes() == before


def test_a_different_tool_version_recomputes(workspace: Workspace) -> None:
    """The tool version is part of the key, so an upgraded extractor does its own work
    rather than inheriting the previous version's."""
    run_stage(workspace, key(tool_version="v1"), Counter(value="old"))

    fresh = Counter(value="new")
    assert run_stage(workspace, key(tool_version="v2"), fresh) == "new"
    assert fresh.calls == 1


def test_a_failed_stage_stores_nothing(workspace: Workspace) -> None:
    """A stored failure would be returned forever by the idempotency check."""
    with pytest.raises(DeterministicError):
        run_stage(workspace, key(), Counter(raises=DeterministicError("bad input")))
    assert workspace.load(key()) is None


# --- retry classification ------------------------------------------------------------


def test_deterministic_errors_are_never_retried() -> None:
    """"Deterministic errors (parse failure, refusal) are never retried" — repeating the
    work cannot change the outcome, and on the vision path it would cost money to prove
    it."""
    compute = Counter(raises=DeterministicError("parse failure"))
    with pytest.raises(DeterministicError):
        run_stage(_null_workspace(), key(), compute, sleep=lambda _: None)
    assert compute.calls == 1


def test_transient_errors_are_retried_at_most_twice(workspace: Workspace) -> None:
    """ARCHITECTURE.md §6 bounds the budget at two retries, so three executions in all."""
    compute = Counter(raises=TransientError("disk busy"))
    with pytest.raises(TransientError):
        run_stage(workspace, key(), compute, sleep=lambda _: None)
    assert compute.calls == 3


def test_a_transient_failure_that_later_succeeds_is_stored(workspace: Workspace) -> None:
    attempts = {"count": 0}

    def flaky() -> str:
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise TransientError("temporarily unavailable")
        return "eventually"

    assert run_stage(workspace, key(), flaky, sleep=lambda _: None) == "eventually"
    assert workspace.load(key()) == "eventually"


def test_backoff_is_exponential() -> None:
    policy = RetryPolicy(base_delay=0.5, multiplier=2.0)
    assert [policy.delay_for(retry) for retry in (1, 2, 3)] == [0.5, 1.0, 2.0]


def test_backoff_is_capped() -> None:
    policy = RetryPolicy(base_delay=1.0, multiplier=10.0, max_delay=30.0)
    assert policy.delay_for(5) == 30.0


def test_retry_after_overrides_the_computed_backoff() -> None:
    """§6 requires Retry-After be honoured. A server that has said when to come back knows
    better than our curve does — including when it asks for longer than our own cap."""
    policy = RetryPolicy(base_delay=0.5, max_delay=30.0)
    assert policy.delay_for(1, retry_after=7.5) == 7.5
    assert policy.delay_for(1, retry_after=120.0) == 120.0


def test_the_runner_waits_for_the_requested_interval(workspace: Workspace) -> None:
    waits: list[float] = []
    compute = Counter(raises=TransientError("rate limited", retry_after=4.0))
    with pytest.raises(TransientError):
        run_stage(workspace, key(), compute, sleep=waits.append)
    assert waits == [4.0, 4.0]


def test_deterministic_errors_carry_their_reason_code() -> None:
    """The failure knows which ReasonCode it maps to, so each caller need not re-derive
    the mapping and risk disagreeing about it."""
    error = DeterministicError("no text layer", reason="pdf_parse_error")
    assert error.reason == "pdf_parse_error"


# --- schema-typed stages -------------------------------------------------------------


def test_a_model_valued_stage_round_trips(workspace: Workspace) -> None:
    decision = RouteDecision(
        page=1,
        route=RouteChoice.OCR,
        signals=PageSignals(
            chars=0, replacement_ratio=0.0, lexicon_hit_rate=0.0, image_coverage=1.0
        ),
        rule_fired=1,
    )
    codec = model_codec(RouteDecision)

    stored = run_stage(workspace, key("route"), lambda: decision, codec=codec)
    replayed = run_stage(
        workspace, key("route"), lambda: pytest.fail("recomputed"), codec=codec
    )
    assert stored == replayed == decision


def test_a_stored_record_that_no_longer_validates_is_rejected(workspace: Workspace) -> None:
    """Cached work must not smuggle an outdated shape into a later run."""
    workspace.store(key("route"), {"page": 1, "route": "vision", "rule_fired": 1})
    with pytest.raises(Exception, match="valid"):
        run_stage(
            workspace, key("route"), lambda: None, codec=model_codec(RouteDecision)
        )


def test_route_is_still_unable_to_express_vision() -> None:
    """Guards the narrowing from the other side: the stored-record test above depends on
    ``vision`` being invalid for a RouteDecision."""
    assert Route.VISION.value not in {member.value for member in RouteChoice}


def _null_workspace() -> Workspace:
    import tempfile
    from pathlib import Path

    return Workspace(Storage(Path(tempfile.mkdtemp())).ensure())
