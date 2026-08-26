"""WP11 — the threshold sweep and its record format (TEST_STRATEGY.md §4).

§4: "this method, not the initial values, is the contract".

Also home to §3's metric envelope (:mod:`baseline`), which shares the same discipline: the
numbers are measured into a committed file, never written down in advance.
"""

from pdfepub2md.calibration.baseline import (
    STATUS_ORDER,
    TOKEN_TOLERANCE,
    WER_TOLERANCE,
    Measurement,
    Regression,
    compare,
    read_baseline,
    write_baseline,
)
from pdfepub2md.calibration.record import from_sidecar, record_pdf, versions_in
from pdfepub2md.calibration.records import (
    CalibrationRecord,
    read_records,
    write_records,
)
from pdfepub2md.calibration.sweep import (
    FABRICATION_WER,
    Candidate,
    Outcome,
    best,
    evaluate,
    grid,
    shipped,
    sweep,
    table,
    word_error_rate,
)

__all__ = [
    "FABRICATION_WER",
    "STATUS_ORDER",
    "TOKEN_TOLERANCE",
    "WER_TOLERANCE",
    "Measurement",
    "Regression",
    "CalibrationRecord",
    "Candidate",
    "Outcome",
    "best",
    "compare",
    "evaluate",
    "from_sidecar",
    "grid",
    "read_baseline",
    "read_records",
    "record_pdf",
    "shipped",
    "sweep",
    "table",
    "versions_in",
    "word_error_rate",
    "write_baseline",
    "write_records",
]
