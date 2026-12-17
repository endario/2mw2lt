"""Capacity tunables read at the point of use from a machine-local file (#2394), so changing one
takes effect at the next gate offer, not the next agent restart. The environment stays the
fallback: an unset file changes nothing. A malformed file is refused loudly and the last good
value is kept — `host_limit` alone falls to a literal default rather than its own env var on a
fresh process's first-ever malformed read, so a staggered restart can't reopen the disagreement
this file exists to close (design.md §3, round 3 critic finding).
"""
from __future__ import annotations

import os
import re
import sys
import tomllib
import unicodedata
from pathlib import Path

import agentjob

# `STEERING_AGENT_SETTINGS` moves it for a test: a guard reading the machine's own file saw that
# machine's capacity rather than the defaults it asserts (#2667).
DEFAULT_PATH = Path(os.environ.get("STEERING_AGENT_SETTINGS") or agentjob.tunables(Path.home()))
KEYS = {"vendor_limit", "agent_limit", "host_limit", "max_workers"}
# A sandboxed launch's image size, in GiB, as the Go agent bounds it (machine/internal/settings, doc 209 §4.4).
SANDBOX_IMAGE_GIB, SANDBOX_IMAGE_GIB_MIN, SANDBOX_IMAGE_GIB_MAX = 32, 4, 1024
# Hours a kept image waits before collection judges it; 0 turns collection off (doc 209 §4.11).
SANDBOX_COLLECT_AFTER, SANDBOX_COLLECT_AFTER_MAX = 1, 8760


def _label() -> str:
    return os.environ.get("STEERING_AGENT_LABEL", "agent")


class _Cache:
    def __init__(self) -> None:
        self.key: tuple[str, int, int] | None = None
        self.table: dict = {}
        self.error: str | None = None
        self.parsed: set[str] = set()


_cache = _Cache()


def validate(data) -> dict:
    if not isinstance(data, dict):
        raise ValueError("is not a table")
    extra = set(data) - {"schema", "capacity", "placement", "routing", "machine", "sandbox", "strays", "go_cache"}
    if extra:
        raise ValueError(f"has an unknown top-level key ({', '.join(sorted(extra))})")
    if "schema" in data and data["schema"] != 1:
        raise ValueError(f"schema {data['schema']!r} is not 1")
    table = data.get("capacity", {})
    if not isinstance(table, dict):
        raise ValueError("[capacity] is not a table")
    extra = set(table) - KEYS
    if extra:
        raise ValueError(f"[capacity] has an unknown key ({', '.join(sorted(extra))})")
    # Zero is a limit, not a malformed one: it drains the work that limit bounds. Refusing it threw
    # the whole file out for the defaults, so a machine set to 0 everywhere kept taking reviews.
    for key, value in table.items():
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"[capacity].{key}={value!r} is not a whole number of at least 0")
    placing = data.get("placement", {})
    if not isinstance(placing, dict):
        raise ValueError("[placement] is not a table")
    extra = set(placing) - {"role", "soft"}
    if extra:
        raise ValueError(f"[placement] has an unknown key ({', '.join(sorted(extra))})")
    if "role" in placing and placing["role"] not in ("dedicated", "workstation"):
        raise ValueError(f"[placement].role={placing['role']!r} is not dedicated or workstation")
    soft = placing.get("soft", 0.75)
    if not isinstance(soft, (int, float)) or isinstance(soft, bool) or not 0 < soft <= 1:
        raise ValueError(f"[placement].soft={soft!r} is not in (0, 1]")
    routing = data.get("routing", {})
    if not isinstance(routing, dict):
        raise ValueError("[routing] is not a table")
    extra = set(routing) - {"judges_exclude", "launches_exclude", "claude_launchers", "worker_forge",
                            "account_uses", "glm_harness", "harnesses", "claude_profiles_exclude"}
    if extra:
        raise ValueError(f"[routing] has an unknown key ({', '.join(sorted(extra))})")
    if routing.get("glm_harness", "claude-code") not in ("claude-code", "zcode"):
        raise ValueError(f"[routing].glm_harness={routing['glm_harness']!r} is not claude-code or zcode")
    if "harnesses" in routing:
        preferences = routing["harnesses"]
        if (not isinstance(preferences, dict) or len(preferences) > 64
                or len(preferences) == 64 and "glm_harness" in routing and "zai" not in preferences):
            raise ValueError("[routing].harnesses is not a table of at most 64 effective vendor preferences")
        for vendor, harness in preferences.items():
            if (not isinstance(vendor, str) or not _PREFERENCE_NAME.fullmatch(vendor)
                    or not isinstance(harness, str) or not _PREFERENCE_NAME.fullmatch(harness)):
                raise ValueError(f"[routing].harnesses gives {vendor!r} {harness!r}, not a vendor and harness identifier")
    if "judges_exclude" in routing and not (isinstance(routing["judges_exclude"], list)
                                            and all(isinstance(v, str) for v in routing["judges_exclude"])):
        raise ValueError("[routing].judges_exclude is not a list of vendor names")
    if "launches_exclude" in routing and not (isinstance(routing["launches_exclude"], list)
                                              and all(isinstance(v, str) for v in routing["launches_exclude"])):
        raise ValueError("[routing].launches_exclude is not a list of harness names")
    if "claude_profiles_exclude" in routing and not (isinstance(routing["claude_profiles_exclude"], list)
                                                     and all(isinstance(v, str) for v in routing["claude_profiles_exclude"])):
        raise ValueError("[routing].claude_profiles_exclude is not a list of profile names")
    # Only the shape: whether each entry names a launcher is the agent's to judge, so a missing
    # binary refuses the launch it would serve and not the limits beside it.
    if "claude_launchers" in routing and not (isinstance(routing["claude_launchers"], list)
                                              and routing["claude_launchers"]):
        raise ValueError("[routing].claude_launchers is not a non-empty list")
    if "account_uses" in routing:
        problem = account_uses_problem(routing["account_uses"])
        if problem:
            raise ValueError(f"[routing].account_uses {problem}")
    if routing.get("worker_forge", "app") not in ("login", "app"):
        raise ValueError(f"[routing].worker_forge={routing['worker_forge']!r} is not login or app")
    machine = data.get("machine", {})
    if not isinstance(machine, dict):
        raise ValueError("[machine] is not a table")
    extra = set(machine) - {"name"}
    if extra:
        raise ValueError(f"[machine] has an unknown key ({', '.join(sorted(extra))})")
    if "name" in machine and not valid_machine_name(machine["name"]):
        raise ValueError(f"[machine].name={machine['name']!r} is not 1 to 64 bytes, trimmed, without a control character")
    sandbox = data.get("sandbox", {})
    if not isinstance(sandbox, dict):
        raise ValueError("[sandbox] is not a table")
    extra = set(sandbox) - {"enabled", "image_gib", "collect_after"}
    if extra:
        raise ValueError(f"[sandbox] has an unknown key ({', '.join(sorted(extra))})")
    if "enabled" in sandbox and not isinstance(sandbox["enabled"], bool):
        raise ValueError(f"[sandbox].enabled={sandbox['enabled']!r} is not true or false")
    gib = sandbox.get("image_gib", SANDBOX_IMAGE_GIB)
    if not isinstance(gib, int) or isinstance(gib, bool) or not SANDBOX_IMAGE_GIB_MIN <= gib <= SANDBOX_IMAGE_GIB_MAX:
        raise ValueError(f"[sandbox].image_gib={gib!r} is not a whole number from {SANDBOX_IMAGE_GIB_MIN} to {SANDBOX_IMAGE_GIB_MAX}")
    hours = sandbox.get("collect_after", SANDBOX_COLLECT_AFTER)
    if not isinstance(hours, int) or isinstance(hours, bool) or not 0 <= hours <= SANDBOX_COLLECT_AFTER_MAX:
        raise ValueError(f"[sandbox].collect_after={hours!r} is not a whole number of hours from 0 to {SANDBOX_COLLECT_AFTER_MAX}")
    # The programs a process standing in a worktree after its parent exited is never reported as a
    # stray for, as the Go agent reads them (machine/internal/settings, #8647).
    strays = data.get("strays", {})
    if not isinstance(strays, dict):
        raise ValueError("[strays] is not a table")
    extra = set(strays) - {"ignore"}
    if extra:
        raise ValueError(f"[strays] has an unknown key ({', '.join(sorted(extra))})")
    if "ignore" in strays and not (isinstance(strays["ignore"], list) and all(
            isinstance(n, str) and 0 < len(n.encode()) <= 64 and "/" not in n and n.isprintable() for n in strays["ignore"])):
        raise ValueError("[strays].ignore is not a list of program names, each 1 to 64 bytes without a slash")
    # The most a Go build cache the agent trims holds, as the Go agent reads it (machine/internal/settings).
    go_cache = data.get("go_cache", {})
    if not isinstance(go_cache, dict):
        raise ValueError("[go_cache] is not a table")
    extra = set(go_cache) - {"max_gib"}
    if extra:
        raise ValueError(f"[go_cache] has an unknown key ({', '.join(sorted(extra))})")
    if "max_gib" in go_cache and not (isinstance(go_cache["max_gib"], int) and not isinstance(go_cache["max_gib"], bool)
                                      and 1 <= go_cache["max_gib"] <= 4096):
        raise ValueError(f"[go_cache].max_gib={go_cache['max_gib']!r} is not a whole number of GiB from 1 to 4096")
    # Kept beside the limits under keys no `[capacity]` entry can take, so one cache holds them all.
    return {**table, **({"placement": placing} if placing else {}),
            **({"routing": routing} if routing else {}), **({"machine": machine} if machine else {})}


# What an account can be declared for, as the daemon reads it (go-account-purposes-design.md §1).
PURPOSES = ("seat", "work", "gate")
_TARGET = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}(/[^\x00-\x1f\x7f]{1,200})?$")
_PREFERENCE_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")


def account_uses_problem(value: object) -> str | None:
    """Why `[routing].account_uses` is not one the daemon would take, or None: at most 64 targets,
    each `vendor` or `vendor/account`, naming a list of distinct purposes. Checked here so a typo
    is caught on the machine and does not cost it its readings."""
    if not isinstance(value, dict) or len(value) > 64:
        return "is not a table of at most 64 accounts"
    for target, purposes in value.items():
        if not isinstance(target, str) or not _TARGET.match(target) or target != target.strip():
            return f"names {target!r}, which is not a vendor or vendor/account"
        if (not isinstance(purposes, list) or any(p not in PURPOSES for p in purposes)
                or len(set(purposes)) != len(purposes)):
            return f"gives {target!r} {purposes!r}, not a list of distinct purposes from {', '.join(PURPOSES)}"
    return None


def account_uses(path: Path = DEFAULT_PATH) -> dict[str, list[str]]:
    """What this machine declares each account for, `{target: [purpose, ...]}`; none declared is
    every account for every purpose."""
    return {k: list(v) for k, v in capacity(path).get("routing", {}).get("account_uses", {}).items()}


def valid_machine_name(value: object) -> bool:
    """The bound Go's census holds a machine's name to, so a name it would refuse is never sent."""
    return (isinstance(value, str) and 0 < len(value.encode()) <= 64 and value.strip() == value
            and not any(unicodedata.category(c) in ("Cc", "Cf") for c in value))


def _state(path: Path) -> tuple[dict, str | None]:
    """`([capacity] table, current error)`, mtime-cached by `(path, size, mtime_ns)` — the path
    is part of the key because a test points different fixtures at this one shared cache within a
    single process. `capacity()` exposes the table alone; `gate_host_limit()` also needs the
    error, to tell "file absent, {}, no error" apart from "malformed, {}, error set"."""
    try:
        st = path.stat()
    except OSError:
        # An absent file is not an error to remember, and it says nothing about a *different*
        # path's own cached state — leaving `_cache` untouched here is what lets a later read of
        # that other path still recognize its own last good value as its own (see the
        # `same_path` check below); clobbering it unconditionally on every absent-file read was
        # the bug a code review caught (#2394).
        return {}, None
    key = (str(path), st.st_size, st.st_mtime_ns)
    if _cache.key == key:
        return _cache.table, _cache.error
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
        table = validate(data)
    except Exception as e:
        err = str(e)
        # A "good value to keep" is only real when the last successful parse this process has
        # cached was for THIS path — reusing whatever the cache holds regardless of path would
        # leak an unrelated path's last-good table into a different path's first-ever failure.
        same_path = _cache.key is not None and _cache.key[0] == key[0]
        table = _cache.table if same_path else {}
        kept = "the last good values" if table else "the environment and hardcoded defaults"
        # Stderr, where an agent's job sends it all the same: `machine_inventory`'s probe reads a
        # child's stdout as the JSON `harness.judges()` answered, and this line broke it.
        print(f"{_label()}: agent.toml {err}; keeping {kept}", file=sys.stderr, flush=True)
        _cache.key, _cache.table, _cache.error = key, table, err
        return table, err
    _cache.key, _cache.table, _cache.error = key, table, None
    _cache.parsed.add(key[0])
    return table, None


def capacity(path: Path = DEFAULT_PATH) -> dict:
    """The raw `[capacity]` table (with `[placement]`, `[routing]` and `[machine]` under the keys `placement`,
    `routing` and `machine` when set), or `{}` when the file is absent or malformed with nothing yet
    cached for it — otherwise the last good table this process parsed for it (the keep-last-good
    discipline this module implements, round 2 review)."""
    return _state(path)[0]


def _positive(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        print(f"{_label()}: {name}={raw!r} is not an integer; using {default}", file=sys.stderr, flush=True)
        return default
    if value < 1:
        print(f"{_label()}: {name}={raw!r} is below 1; using 1", file=sys.stderr, flush=True)
        return 1
    return value


def gate_host_limit(path: Path = DEFAULT_PATH) -> int:
    """Every agent on this machine together, not just this one. A host can run several side by
    side, and a per-agent limit bounds none of them jointly, so each fills its own and they
    oversubscribe one machine's CPU (#1780)."""
    table, error = _state(path)
    if "host_limit" in table:
        return table["host_limit"]
    if error is not None and str(path) not in _cache.parsed:
        return 3
    return _positive("STEERING_GATE_HOST_LIMIT", 3)


def max_workers(path: Path = DEFAULT_PATH) -> int:
    table = capacity(path)
    return table["max_workers"] if "max_workers" in table else _positive("STEERING_MAX_WORKERS", 8)


def gate_drain(path: Path = DEFAULT_PATH) -> str | None:
    """Why this machine takes no new gate run, or None: a gate limit at 0. A running one finishes."""
    return "drained: [capacity].host_limit is 0" if gate_host_limit(path) == 0 else None


def launch_drain(path: Path = DEFAULT_PATH) -> str | None:
    """Why this machine starts no new worker, or None. A running one is left alone."""
    return "drained: [capacity].max_workers is 0" if max_workers(path) == 0 else None


def placement(path: Path = DEFAULT_PATH) -> dict:
    """What this machine tells the orchestrator it is for (doc 146 §2.1): its role, its threshold,
    `host_limit` and `max_workers`. A workstation unless its file says otherwise: a review host
    is one by its `[placement]` role, since no file declares one (doc 136 §3's listing went at
    the alias cut)."""
    table = capacity(path).get("placement", {})
    return {"role": table.get("role", "workstation"),
            "soft": float(table.get("soft", 0.75)), "capacity": gate_host_limit(path),
            "workers": max_workers(path)}


def judges_exclude(path: Path = DEFAULT_PATH) -> set[str] | None:
    """The vendors this machine withholds from judging, or None when the file holds no opinion and
    `STEERING_JUDGES_EXCLUDE` decides. An empty list is an opinion: nothing is withheld."""
    routing = capacity(path).get("routing", {})
    if "judges_exclude" not in routing:
        return None
    return {v.strip() for v in routing["judges_exclude"] if v.strip()}


def launches_exclude(path: Path = DEFAULT_PATH) -> set[str]:
    """The harnesses this machine withholds from launching, as the Go agent reads the same key. An
    absent key withholds nothing."""
    return {v.strip() for v in capacity(path).get("routing", {}).get("launches_exclude", []) if v.strip()}


def glm_harness(path: Path = DEFAULT_PATH) -> str:
    """Which harness the machine's glm judge runs: "zcode" (ZCode, zcode-app-cli) or "claude-code"
    (the claude-glm wrapper, the default when the file holds no opinion or a malformed one). One
    knob, no env twin — a deliberate divergence from judges_exclude (plans/
    2026-10-13-zcode-glm-judge-design.md §The flag)."""
    return capacity(path).get("routing", {}).get("glm_harness", "claude-code")


def harness_preferences(path: Path = DEFAULT_PATH) -> dict[str, str]:
    """What builders prefer per vendor; the judge default is not a declaration."""
    routing = capacity(path).get("routing", {})
    preferences = {}
    if "glm_harness" in routing:
        legacy = routing["glm_harness"]
        preferences["zai"] = "claude" if legacy == "claude-code" else legacy
    return {**preferences, **routing.get("harnesses", {})}


def claude_profiles_exclude(path: Path = DEFAULT_PATH) -> list[str]:
    """The `claude-<name>` profiles this machine has that are not offered, though they work by hand
    (6814-profile-discovery/design.md §2.7)."""
    return capacity(path).get("routing", {}).get("claude_profiles_exclude", [])


def worker_forge(path: Path = DEFAULT_PATH) -> str:
    """Whose GitHub credential a worker launched here holds (doc 181 §5): `app`, the App's
    installation token, unless the file says `login`, the machine's own (#5121)."""
    return capacity(path).get("routing", {}).get("worker_forge", "app")


def machine_name(path: Path = DEFAULT_PATH) -> str | None:
    """The name the console shows this machine by, or None when the file names none and the
    hostname stands in."""
    return capacity(path).get("machine", {}).get("name")
