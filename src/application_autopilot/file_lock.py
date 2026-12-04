"""Cross-platform exclusive file locks and process stopping.

`fcntl` (used before for locks) and `os.killpg` exist only on macOS and Linux. On Windows the
modules that imported `fcntl` could not even be loaded, so the draft queue, application sessions
and tracker sync crashed there. These helpers use `fcntl` on macOS/Linux and `msvcrt` on Windows.
"""

from __future__ import annotations

import os
import signal
import sys
import time
from typing import IO

if sys.platform == "win32":
    import msvcrt

    def lock(handle: IO, *, blocking: bool = True) -> None:
        """Take an exclusive lock on an open file. Non-blocking: raise BlockingIOError if it is taken."""
        while True:
            handle.seek(0)  # msvcrt locks a byte range from the current position: always the first byte
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError as exc:
                if not blocking:
                    raise BlockingIOError(str(exc)) from exc
                time.sleep(0.05)  # LK_LOCK gives up after ~10 s; keep waiting like fcntl.flock does

    def unlock(handle: IO) -> None:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass  # already released (closing the file releases it too)

else:
    import fcntl

    def lock(handle: IO, *, blocking: bool = True) -> None:
        """Take an exclusive lock on an open file. Non-blocking: raise BlockingIOError if it is taken."""
        fcntl.flock(handle, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)

    def unlock(handle: IO) -> None:
        fcntl.flock(handle, fcntl.LOCK_UN)


def terminate_process_group(pid: int) -> None:
    """Stop a process started with start_new_session=True, with its children where the OS allows.

    Raises OSError when the process cannot be signalled (for example, it already ended).
    """
    if hasattr(os, "killpg"):
        os.killpg(int(pid), signal.SIGTERM)
    else:  # Windows: no process groups here; os.kill with SIGTERM terminates the process
        os.kill(int(pid), signal.SIGTERM)
