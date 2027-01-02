"""Whether a launched session's gh calls reach the meter the agent put first on its PATH
(machine/internal/ghmeter)."""
from __future__ import annotations

import os
from pathlib import Path


def root() -> Path:
    """The meter's home under the agent's state root (`agentjob.root`), read here directly so
    this module stays a leaf the enroll client may import; the path is frozen by the data already
    recorded under it."""
    return Path.home() / ".local" / "share" / "2mw2lt-agent" / "gh-calls"


def shadowed(path: str) -> str | None:
    """Why this session's own PATH does not count its gh calls, or None when it does or the session
    is not metered. The launch puts the metering gh first, but a shell profile that runs afterwards
    can put another before it, which then execs the real gh without passing the meter (#4515)."""
    meter_root = root().resolve()
    entries = [Path(part) for part in path.split(os.pathsep) if part]
    leaf = next((e for e in entries if e.resolve().parent == meter_root), None)
    if leaf is None:
        return None
    first = next((e / "gh" for e in entries if (e / "gh").is_file() and os.access(e / "gh", os.X_OK)), None)
    if first is None or first.resolve() == (leaf / "gh").resolve():
        return None
    return (f"gh meter: {first} comes before this session's metering gh ({leaf / 'gh'}), so its GitHub "
            f"calls are not counted; put {leaf} first on PATH in the shell's startup")
