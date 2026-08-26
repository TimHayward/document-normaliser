"""The stage runner: idempotency and the retry policy (PIPELINE.md, ARCHITECTURE.md §9).

Two framework rules meet here.

**Idempotency.** PIPELINE.md's preamble: "Every stage is idempotent by construction: its
output is stored under (file_sha256, page_number|item_id, stage_name, tool_version) and a
stage finding its key present returns the stored output." ARCHITECTURE.md §9 explains why
it has to be structural rather than best-effort: the queue delivers at least once, so
duplicate execution is not an error case but the normal case, and "a stage finding its
output key present returns it without recomputation" is what makes duplicates harmless.

**Retry classification.** PIPELINE.md divides every failure into ``transient`` (retried,
bounded, with backoff) and ``deterministic`` (never retried). The distinction is not about
severity but about whether repeating the work could possibly change the outcome. A parse
failure or a content refusal will fail identically forever; retrying it burns time, and on
the vision path burns money, for a guaranteed identical result.

This module is deliberately generic. WP07's Tesseract wrapper and WP08's API client
inherit the policy by calling :func:`run_stage` rather than each implementing their own
notion of what a retry means.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pdfepub2md.schemas import Contract
from pdfepub2md.store import StageKey, Workspace


class StageError(Exception):
    """Base for failures raised out of a pipeline stage."""


class TransientError(StageError):
    """A failure that repeating the work might resolve.

    PIPELINE.md names I/O errors, and API 429 and 5xx responses. ``retry_after`` carries a
    server's ``Retry-After`` hint, which ARCHITECTURE.md §6 requires be honoured — a
    server that has told us when to come back knows better than our backoff curve does.
    """

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class DeterministicError(StageError):
    """A failure that will recur identically. Never retried.

    PIPELINE.md names parse failures and content refusals. Carries the
    :class:`~pdfepub2md.schemas.ReasonCode` the caller should record, so the mapping from
    failure to reason lives with the failure instead of being re-derived by each caller.
    """

    def __init__(self, message: str, reason: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """ARCHITECTURE.md §6: "retried at most twice on transient errors ... with exponential
    backoff honouring Retry-After".

    ``max_retries`` counts retries, not attempts, so the default of 2 permits three
    executions in total. This is a separate counter from ``FileTask.attempt``, which
    INTERFACES.md §8 bounds to 2: that one counts whole-file redeliveries after a worker
    is lost, and one file attempt contains many stage attempts.
    """

    max_retries: int = 2
    base_delay: float = 0.5
    multiplier: float = 2.0
    max_delay: float = 30.0

    def delay_for(self, retry: int, retry_after: float | None = None) -> float:
        """Seconds to wait before *retry* (1-based).

        An explicit ``Retry-After`` wins outright, including when it is longer than
        ``max_delay``: the cap exists to stop our own backoff running away, not to let us
        ignore a rate limit we were explicitly given.
        """
        if retry_after is not None:
            return max(0.0, retry_after)
        return min(self.max_delay, self.base_delay * (self.multiplier ** (retry - 1)))


DEFAULT_RETRY = RetryPolicy()

#: Encode/decode pair for a stage whose output is already JSON-compatible.
Codec = tuple[Callable[[Any], Any], Callable[[Any], Any]]


def model_codec(model: type[Contract]) -> Codec:
    """Codec for a stage returning an INTERFACES.md payload.

    Decoding validates, so a stored record that no longer satisfies the current schema is
    rejected rather than resurrected. Combined with the tool-version part of the stage key,
    this means cached work can never smuggle an outdated shape into a later run.
    """
    return (
        lambda value: value.model_dump(mode="json", exclude_none=True),
        lambda raw: model.model_validate(raw),
    )


def run_stage[T](
    workspace: Workspace,
    key: StageKey,
    compute: Callable[[], T],
    *,
    codec: Codec | None = None,
    policy: RetryPolicy = DEFAULT_RETRY,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Run one stage idempotently, retrying transient failures.

    Returns the stored output if this exact key already has one, without calling
    *compute*. Otherwise computes, stores and returns.

    :raises DeterministicError: immediately, without retrying.
    :raises TransientError: after the retry budget is exhausted.
    """
    encode, decode = codec or (lambda value: value, lambda raw: raw)

    stored = workspace.load(key)
    if stored is not None:
        return decode(stored)  # type: ignore[no-any-return]

    last: TransientError | None = None
    for attempt in range(policy.max_retries + 1):
        try:
            result = compute()
        except DeterministicError:
            raise
        except TransientError as error:
            last = error
            if attempt == policy.max_retries:
                break
            sleep(policy.delay_for(attempt + 1, error.retry_after))
            continue

        workspace.store(key, encode(result))
        return result

    assert last is not None
    raise last
