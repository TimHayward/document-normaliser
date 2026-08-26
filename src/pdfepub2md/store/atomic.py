"""Atomic file replacement that survives a concurrent reader on Windows.

Every durable write in this system is temp-and-rename: write the new content to a temporary
file beside the destination, then ``os.replace`` it into place. The rename is the atomic
step, and it is what stops a reader from ever observing half a manifest or half a blob.

On POSIX that is the end of the story — a rename over an open file succeeds, and existing
readers keep their handle on the old inode. **Windows does not work that way.** A rename
onto a path that any other handle has open fails outright with ``WinError 5`` (access
denied) or ``WinError 32`` (sharing violation), unless every one of those handles was opened
with ``FILE_SHARE_DELETE`` — which Python's ``open()`` does not request.

Two things routinely hold such a handle for a few milliseconds:

- a reader of the file we are replacing (the UI polls ``manifest.json`` continuously, and
  a worker reads stage outputs and blobs), and
- the machine itself — antivirus and search indexers open newly created files to scan them,
  which is why this fails on an idle developer machine as readily as under load.

Both are transient by nature, so the remedy is to retry the rename briefly rather than to
abandon atomicity. Retrying does not weaken the guarantee: ``os.replace`` is still atomic
whenever it succeeds, and it has no effect at all when it fails.

Found when ``JobStore._write`` raised ``PermissionError`` out of ``POST /jobs`` roughly once
in four full test runs. The orchestrator is the sole writer of job state (ARCHITECTURE.md
§4), so a lost rename there is not a slow request — it is a state transition that silently
did not happen.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

#: Windows error codes meaning "someone else has this file open". 5 is ERROR_ACCESS_DENIED,
#: 32 is ERROR_SHARING_VIOLATION; both arise here for the same underlying reason.
SHARING_ERRORS = frozenset({5, 32})

#: Long enough to outlast a scanner or a polling reader, short enough that a genuine
#: permissions problem still surfaces promptly. Worst case is under half a second.
MAX_ATTEMPTS = 20
RETRY_PAUSE = 0.02


def replace_atomically(
    temp: Path | str,
    destination: Path,
    *,
    attempts: int = MAX_ATTEMPTS,
    pause: float = RETRY_PAUSE,
) -> None:
    """``os.replace``, retried while the destination is held open by someone else.

    Only sharing violations are retried. A ``PermissionError`` raised anywhere without a
    Windows error code — every such error on POSIX, and a genuine ACL problem on Windows —
    propagates on the first attempt, because retrying it would turn a clear failure into a
    slow one.
    """
    for remaining in range(attempts - 1, -1, -1):
        try:
            os.replace(temp, destination)
            return
        except PermissionError as error:
            if remaining == 0 or getattr(error, "winerror", None) not in SHARING_ERRORS:
                raise
            time.sleep(pause)
