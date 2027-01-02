"""The shape of a machine's `agent.toml`, which the Go agent reads (machine/internal/settings): what
install and an activation hold the file to before they write it.
"""
from __future__ import annotations

import re
import unicodedata

KEYS = {"vendor_limit", "agent_limit", "host_limit", "max_workers"}
# A sandboxed launch's image size, in GiB, as the Go agent bounds it (machine/internal/settings, doc 209 §4.4).
SANDBOX_IMAGE_GIB, SANDBOX_IMAGE_GIB_MIN, SANDBOX_IMAGE_GIB_MAX = 32, 4, 1024
# Hours a kept image waits before collection judges it; 0 turns collection off (doc 209 §4.11).
SANDBOX_COLLECT_AFTER, SANDBOX_COLLECT_AFTER_MAX = 1, 8760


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
    # Kept beside the limits under keys no `[capacity]` entry can take.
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


def valid_machine_name(value: object) -> bool:
    """The bound Go's census holds a machine's name to, so a name it would refuse is never sent."""
    return (isinstance(value, str) and 0 < len(value.encode()) <= 64 and value.strip() == value
            and not any(unicodedata.category(c) in ("Cc", "Cf") for c in value))
