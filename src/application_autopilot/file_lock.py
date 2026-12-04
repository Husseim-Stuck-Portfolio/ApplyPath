"""Cross-platform exclusive file locks, process checks and process stopping.

`fcntl` (used before for locks) and `os.killpg` exist only on macOS and Linux. On Windows the
modules that imported `fcntl` could not even be loaded, so the draft queue, application sessions
and tracker sync crashed there. These helpers use `fcntl` on macOS/Linux and `msvcrt` on Windows.

`os.kill(pid, 0)` is the usual "is this process still running?" check on macOS/Linux, but on
Windows signal 0 is CTRL_C_EVENT: it sends Ctrl+C to the whole console, which stops ApplyPath
itself (and the test run) with KeyboardInterrupt. Use `process_alive` instead.
"""

from __future__ import annotations

import os
import signal
import sys
import time
from typing import IO

if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _STILL_ACTIVE = 259
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    _kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CloseHandle.restype = wintypes.BOOL

    def process_alive(pid: int) -> bool:
        """True while the process with this id is running. Never sends it a signal."""
        if int(pid) <= 0:
            return False
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == _STILL_ACTIVE
        finally:
            _kernel32.CloseHandle(handle)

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

    def process_alive(pid: int) -> bool:
        """True while the process with this id is running. Signal 0 only checks, it sends nothing."""
        if int(pid) <= 0:
            return False
        try:
            os.kill(int(pid), 0)
        except OSError:
            return False
        return True


def terminate_process_group(pid: int) -> None:
    """Stop a process started with start_new_session=True, with its children where the OS allows.

    Raises OSError when the process cannot be signalled (for example, it already ended).
    """
    if hasattr(os, "killpg"):
        os.killpg(int(pid), signal.SIGTERM)
    else:  # Windows: no process groups here; os.kill with SIGTERM terminates the process
        os.kill(int(pid), signal.SIGTERM)
