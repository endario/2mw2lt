"""A sandboxed launch's bearer (#10265): the one credential of its agent's its cage holds, good for
nothing but its own session's requests through the agent's relay.

The agent keeps it in a file of its own, mode 0600, outside the worktree, and the launch's
environment names only where (#11546): a variable holding the bearer itself is in every shell the
session runs, so a worker's own `env` printed one into its transcript. It is read at each request,
never cached, so a bearer the agent re-mints (`rotate.py`, for one disclosed) reaches a running
session without a restart.

`STEERING_LAUNCH_BEARER` is what an agent before #11546 set, the bearer itself: read only where no
file is named, for a launch started before its agent was upgraded, and set by no agent now."""
from __future__ import annotations

import os
from pathlib import Path

FILE_ENV = "STEERING_LAUNCH_BEARER_FILE"
LEGACY_ENV = "STEERING_LAUNCH_BEARER"


def launched() -> bool:
    """Whether this session is a sandboxed launch its agent relays for."""
    return bool(os.environ.get(FILE_ENV) or os.environ.get(LEGACY_ENV))


def bearer() -> str | None:
    """The launch's bearer as its agent keeps it now, or None for a session that is no sandboxed
    launch. OSError when the file the environment names cannot be read: a launch is never sent on
    the machine's credential in its place."""
    path = os.environ.get(FILE_ENV)
    if not path:
        return os.environ.get(LEGACY_ENV) or None
    try:
        held = Path(path).read_text().strip()
    except OSError as e:
        raise OSError(f"this sandboxed launch's bearer, in {path}, could not be read: {e.strerror or e}") from None
    if not held:
        raise OSError(f"this sandboxed launch's bearer file {path} is empty")
    return held
