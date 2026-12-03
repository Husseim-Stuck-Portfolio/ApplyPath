"""Best-effort private file modes across operating systems."""

from __future__ import annotations

import os


def restrict_file_descriptor(descriptor: int, mode: int = 0o600) -> None:
    """Set restrictive POSIX permissions when the OS exposes descriptor chmod.

    Windows uses the folder's inherited access-control list; ``fchmod`` is not
    available there. Callers still use atomic replacement and local data folders.
    """
    chmod = getattr(os, "fchmod", None)
    if chmod is None:
        return
    try:
        chmod(descriptor, mode)
    except (OSError, NotImplementedError):
        return
