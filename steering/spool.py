"""The workspace spool (doc 16 §11.2): where a hook admits an observation durably before the
daemon has it. One file per occurrence; a file is claimed by rename before it is read, so the
sender's delete and the sweep's move cannot race over one file."""
from __future__ import annotations

import json
import os
from pathlib import Path

import atomic_file
import loopio

CAP = 2000  # advisory: parallel hooks can overshoot it by a few; the sweep's count is the signal

# The frame kinds the orchestrator's say spool keeps for a session (`link.keep`), and so the ones
# a reader receipts by id: a kept frame leaves the spool only on its reader's receipt. A kind kept
# but not receipted was handed to every hold until `REPLAY_LIMIT` dropped it, one per hold.
OWED = frozenset({"say", "room"})


def owed_id(frame: object) -> str | None:
    """The id a reader receipts for this frame, or None when the spool cannot be owing it. A member's
    request is a say carrying its directive: the holder's answer settles it, and a receipt of it is
    refused `received-not-a-say`."""
    if (isinstance(frame, dict) and frame.get("kind") in OWED and isinstance(frame.get("id"), str)
            and "directive" not in frame):
        return frame["id"] or None
    return None


def spool_dir(workspace: Path) -> Path:
    return workspace / ".claude" / "steering-spool"


def _blocking(site: str) -> None:
    loopio.blocking(f"spool.{site}")


def fsync_dir(d: Path) -> None:
    atomic_file.fsync_dir(d, observe=_blocking)


def write_atomic(path: Path, data: str | bytes, mode: int | None = None, *, overwrite: bool = True) -> None:
    atomic_file.write_atomic(path, data, mode, overwrite=overwrite, observe=_blocking)


def write_atomic_at(dir_fd: int, name: str, data: str | bytes, mode: int | None = None) -> None:
    atomic_file.write_atomic_at(dir_fd, name, data, mode)


def ensure_dir(d: Path) -> None:
    """Create a directory durably: on first use its parent's entry for it is synced too."""
    if d.is_dir():
        return
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    fsync_dir(d.parent)


def admit_at(d: Path, key: str, value: dict, cap: int | None = CAP) -> Path | None:
    """Write one keyed claim durably in `d`; None when that spool is over its cap."""
    ensure_dir(d)
    if cap is not None and sum(1 for _ in d.glob("*.json")) >= cap:
        return None
    final = d / f"{key}.json"
    write_atomic(final, json.dumps(value, sort_keys=True))
    return final


def admit(workspace: Path, o: dict) -> Path | None:
    """Write the observation durably. None lets the hook answer while counts expose the cap."""
    return admit_at(spool_dir(workspace), o["occurrence"], o)


def claim(path: Path) -> Path | None:
    """Take a spool file for delivery by renaming it; None if someone else already did."""
    claimed = path.with_suffix(".claimed")
    try:
        os.rename(path, claimed)
    except FileNotFoundError:
        return None
    return claimed
