"""WP04 — job and file state machines, the sole writer of manifest state."""

from pdfepub2md.orchestrator.orchestrator import MAX_ATTEMPTS, Orchestrator, Recovery
from pdfepub2md.orchestrator.states import (
    TERMINAL_FILE_STATES,
    TERMINAL_JOB_STATES,
    IllegalTransition,
    aggregate,
    check_file_transition,
    check_job_transition,
    is_file_terminal,
    is_job_terminal,
)
from pdfepub2md.orchestrator.store import JobNotFound, JobStore

__all__ = [
    "MAX_ATTEMPTS",
    "TERMINAL_FILE_STATES",
    "TERMINAL_JOB_STATES",
    "IllegalTransition",
    "JobNotFound",
    "JobStore",
    "Orchestrator",
    "Recovery",
    "aggregate",
    "check_file_transition",
    "check_job_transition",
    "is_file_terminal",
    "is_job_terminal",
]
