"""The job and file state machines (ARCHITECTURE.md §6, decision D5).

§6 gives the transitions; this module is their only implementation, so an illegal
transition is impossible rather than merely discouraged:

```
Job:  CREATED → VALIDATING → RUNNING → COMPLETED
                                     → COMPLETED_WITH_ERRORS   (≥1 file not SUCCEEDED, ≥1 SUCCEEDED)
                                     → FAILED                  (0 files SUCCEEDED)
      CREATED|VALIDATING|RUNNING → CANCELLED

File: QUEUED → PROCESSING → SUCCEEDED
                          → FAILED      (unrecoverable error mid-pipeline)
      QUEUED → REJECTED               (pre-processing refusal)
```

The aggregation rule is the subtle part, and §6 states it precisely. A bundle where every
file was rejected is FAILED, not COMPLETED_WITH_ERRORS: "0 files SUCCEEDED" is the test,
and reporting partial success for a job that produced nothing would be a lie the UI would
faithfully repeat.

§6 also fixes what happens between files: "file isolation is absolute. No exception,
timeout or refusal in one file's worker may alter another file's state."
"""

from __future__ import annotations

from pdfepub2md.schemas import FileState, JobState

#: Legal file transitions. A REJECTED file never entered processing; §6 reaches it only
#: from QUEUED, because rejection is a *pre-processing* refusal — limits, type sniff, DRM,
#: a missing password. A file that failed midway through the pipeline is FAILED.
FILE_TRANSITIONS: dict[FileState, frozenset[FileState]] = {
    FileState.QUEUED: frozenset({FileState.PROCESSING, FileState.REJECTED}),
    FileState.PROCESSING: frozenset(
        # Back to QUEUED is the heartbeat-lapse requeue of §9, not a normal transition.
        {FileState.SUCCEEDED, FileState.FAILED, FileState.QUEUED}
    ),
    FileState.SUCCEEDED: frozenset(),
    FileState.FAILED: frozenset(),
    FileState.REJECTED: frozenset(),
}

JOB_TRANSITIONS: dict[JobState, frozenset[JobState]] = {
    JobState.CREATED: frozenset({JobState.VALIDATING, JobState.CANCELLED}),
    JobState.VALIDATING: frozenset({JobState.RUNNING, JobState.CANCELLED}),
    JobState.RUNNING: frozenset(
        {
            JobState.COMPLETED,
            JobState.COMPLETED_WITH_ERRORS,
            JobState.FAILED,
            JobState.CANCELLED,
        }
    ),
    JobState.COMPLETED: frozenset(),
    JobState.COMPLETED_WITH_ERRORS: frozenset(),
    JobState.FAILED: frozenset(),
    JobState.CANCELLED: frozenset(),
}

TERMINAL_FILE_STATES = frozenset(
    {FileState.SUCCEEDED, FileState.FAILED, FileState.REJECTED}
)
TERMINAL_JOB_STATES = frozenset(
    {
        JobState.COMPLETED,
        JobState.COMPLETED_WITH_ERRORS,
        JobState.FAILED,
        JobState.CANCELLED,
    }
)


class IllegalTransition(Exception):
    """An attempt to move a state machine somewhere §6 does not permit.

    Raised rather than tolerated. The orchestrator is the sole writer of state
    (ARCHITECTURE.md §9), so a rejected transition means a caller's model of the system has
    diverged from the system — which is worth failing loudly over, not silently correcting.
    """


def check_file_transition(current: FileState, target: FileState) -> None:
    if target not in FILE_TRANSITIONS[current]:
        raise IllegalTransition(f"file cannot move {current.value} → {target.value}")


def check_job_transition(current: JobState, target: JobState) -> None:
    if target not in JOB_TRANSITIONS[current]:
        raise IllegalTransition(f"job cannot move {current.value} → {target.value}")


def is_file_terminal(state: FileState) -> bool:
    return state in TERMINAL_FILE_STATES


def is_job_terminal(state: JobState) -> bool:
    return state in TERMINAL_JOB_STATES


def aggregate(file_states: list[FileState]) -> JobState | None:
    """The job's terminal state, or ``None`` while any file is still in flight.

    §6's rule exactly: COMPLETED when every file succeeded; FAILED when none did;
    COMPLETED_WITH_ERRORS in between. A REJECTED file counts as "not SUCCEEDED" — it is
    terminal and it produced no output, which is what the distinction is measuring.
    """
    if not file_states:
        return JobState.FAILED
    if not all(is_file_terminal(state) for state in file_states):
        return None

    succeeded = sum(1 for state in file_states if state is FileState.SUCCEEDED)
    if succeeded == len(file_states):
        return JobState.COMPLETED
    if succeeded == 0:
        return JobState.FAILED
    return JobState.COMPLETED_WITH_ERRORS
