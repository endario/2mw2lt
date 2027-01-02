"""The account a harness's configuration directory names."""
from __future__ import annotations

import re
from pathlib import Path

import machine_harness as harness

_NOT_ACCOUNT = re.compile(r"[^a-z0-9._-]+")


def account_of(config_dir: Path, provider: str = "claude") -> str:
    """Which account on this machine, named by the config directory the harness is using rather
    than by the address signed in there. The session and the brain derive it from the same path,
    and it carries nothing personal — `agent` is mirrored to the room, and an address is not
    something a homeserver needs.

    The harness's own default directory is `default`; anything else is its own name, reduced to
    a single token because the verb grammar splits on whitespace and a directory name does not
    have to be one."""
    name = Path(config_dir).name
    h = harness.of(provider)
    if h is not None and name == h.config:
        return "default"
    # Lowered a character at a time, as Go's strings.ToLower does (`accounts.Label`): `str.lower`
    # turns İ into two characters, and the label must be the one the Go agent derives (#6766).
    lowered = "".join(c.lower()[:1] for c in name.lstrip("."))
    return _NOT_ACCOUNT.sub("-", lowered).strip("-")[:64] or "default"
