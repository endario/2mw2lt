"""The current install, taken at every call (#7185).

A long-lived session's own skill text pins the plugin-cache path it loaded, so a script invoked
from it keeps running the release the session started on however many installs landed since. The
launcher resolves the current install for the hooks and for `exec`; this module is the same
resolution for every script a session runs directly: an entry script invoked from a stale
versioned cache path hands its turn to the same script in the newest complete install, argv,
stdin and exit code kept. Nothing forwards from a checkout or the launcher's own resolved path,
and only a strictly newer version is taken, so no two installs hand the turn to each other.

The install taken is the harness's own. A harness keeps `plugins/cache` under its configuration
directory, so the cache a script was invoked from says which harness's record to read (#11894
found a ZCode session's scripts judged by Claude Code's installs): never another harness's.
"""
from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path

_PLUGIN = "2mw2lt@2mw2lt"
_REQUIRED = ("steering/enroll/observe.py", "steering/enroll/readout.py")

# How each harness refreshes this plugin from its marketplace (#1795): the action a session is
# told when the release outruns the pack it runs, None where no command of its does. The action is
# each harness's own syntax. The table names every harness the registry holds, as HARNESSES is held
# to it, so one registered without a row here is refused rather than told nothing (#10062); UPDATE
# takes its harnesses from the registry.
_REGISTRY = json.loads(
    (Path(__file__).resolve().parents[1] / "harness_identity.json").read_text())["harnesses"]
# A ZCode launch names the zcode it runs in STEERING_ZCODE_BINARY (interactive.ZcodeCLIEnv): a bare name is
# whichever zcode PATH finds first, and a login's own older build there refuses the refresh (#12649).
_ZCODE = shlex.quote(os.environ.get("STEERING_ZCODE_BINARY") or "zcode")
_ACTIONS = {"claude": "claude plugin update 2mw2lt@2mw2lt", "codex": "codex plugin add 2mw2lt@2mw2lt",
            "zcode": f"{_ZCODE} plugins marketplace update 2mw2lt && {_ZCODE} plugins update 2mw2lt@2mw2lt",
            "opencode": None, "devin": None, "antigravity": None, "antigravity-cli": None}
_UNNAMED = sorted(e["name"] for e in _REGISTRY if e["name"] not in _ACTIONS)
if _UNNAMED:
    raise ImportError(f"the plugin refresh names no row for {_UNNAMED}: give each a command, or None")
UPDATE = {e["name"]: _ACTIONS[e["name"]] for e in _REGISTRY if _ACTIONS[e["name"]]}


def _key(name: str) -> tuple:
    return tuple(int(part) if part.isdigit() else -1 for part in name.split("."))


def _config_dir() -> Path:
    if named := os.environ.get("CLAUDE_CONFIG_DIR"):
        return Path(named)
    return Path(os.environ.get("HOME", "~")).expanduser() / ".claude"


def _complete(pack: Path) -> bool:
    return all((pack / e).is_file() for e in _REQUIRED)


def _entries(doc: object) -> list[dict]:
    """This plugin's entries in an install record, whichever harness wrote it: Claude Code maps
    the plugin's id to its entries, and ZCode lists its entries, each with its id."""
    plugins = doc.get("plugins") if isinstance(doc, dict) else None
    if isinstance(plugins, list):
        return [row for row in plugins if isinstance(row, dict) and row.get("id") == _PLUGIN]
    rows = plugins.get(_PLUGIN) if isinstance(plugins, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _current(config: Path) -> Path | None:
    """The launcher's own rule (launch.py): the newest complete install the harness records, else
    the highest complete version in the cache."""
    found: list[Path] = []
    try:
        doc = json.loads((config / "plugins" / "installed_plugins.json").read_text())
    except (OSError, ValueError):
        doc = {}
    for entry in _entries(doc):
        if isinstance(p := entry.get("installPath"), str) and p:
            found.append(Path(p))
    found = [p for p in found if p.is_dir() and _complete(p)]
    if found:
        return max(found, key=lambda d: _key(d.name))
    root = config / "plugins" / "cache" / "2mw2lt" / "2mw2lt"
    try:
        versions = sorted((d for d in root.iterdir() if d.is_dir()), key=lambda d: _key(d.name))
    except OSError:
        return None
    for d in reversed(versions):
        if _complete(d):
            return d
    return None


def installed() -> list[str]:
    """The versions of the complete installs the harness records for this plugin, newest first by
    the cache pack's name (#11894): what a session's own module is judged against, since a pack
    another scope still holds is one a resumed session loads again. A record that cannot be read
    names none.

    Read from the configuration directory `CLAUDE_CONFIG_DIR` names, or the home's Claude Code one,
    and not from the cache a script was invoked from, as `take()` reads: its one caller asks it of a
    Claude Code session alone (holder.KEEPS_LOADED_TOOLS). A harness added there would need this to
    ask that session's own cache."""
    try:
        doc = json.loads((_config_dir() / "plugins" / "installed_plugins.json").read_text())
    except (OSError, ValueError):
        return []
    found = []
    for entry in _entries(doc):
        if isinstance(p := entry.get("installPath"), str) and p and _complete(Path(p)):
            found.append(Path(p).name)
    return sorted(found, key=_key, reverse=True)


def _cache_pack(path: Path) -> Path | None:
    """The versioned cache pack a running script sits in — plugins/cache/2mw2lt/2mw2lt/<version> —
    or None: a checkout, a workspace launcher's resolved pack without a version name, or anything
    else forwards nothing."""
    for pack in (path, *path.parents):
        rungs = [rung.name for rung in list(pack.parents)[:3]]
        if rungs == ["2mw2lt", "2mw2lt", "cache"]:
            return pack
    return None


def _owner_of(pack: Path) -> Path | None:
    """The configuration directory whose `plugins` holds a versioned cache pack, or None where no
    one does: the harness that keeps that cache, asked of the pack's own place and not of a name."""
    plugins = pack.parents[3] if len(pack.parents) > 3 else None
    return plugins.parent if plugins is not None and plugins.name == "plugins" else None


def take() -> None:
    """Hand the running entry script to the current install of the harness whose cache it was
    invoked from, when that is a newer versioned cache pack holding the same script. Called at
    door's import, before any script's own work."""
    if os.environ.get("STEERING_PLUGIN_PIN"):
        return  # a run that says which install it means keeps it
    try:
        mine = Path(sys.modules["__main__"].__file__).resolve()
    except (AttributeError, TypeError, OSError):
        return
    pack = _cache_pack(mine)
    if pack is None:
        return
    # The harness that keeps this cache keeps the record of its installs. A cache under no
    # configuration directory's `plugins` names no harness, and is judged as it was.
    current = _current(_owner_of(pack) or _config_dir())
    if current is None or not current.is_dir() or current == pack:
        return
    if not _cache_pack(current) or _key(current.name) <= _key(pack.name) or not _complete(current):
        return
    same = current / mine.relative_to(pack)
    if not same.is_file():
        return
    # What this process was invoked from survives the exec: the harness pinned the pack it loaded,
    # so the pack a script was invoked from is the session's own plugin version, whatever install
    # the scripts run on after this (#7185).
    os.environ["STEERING_PLUGIN_FROM"] = pack.name
    os.execv(sys.executable, [sys.executable, str(same), *sys.argv[1:]])


def invoked() -> str | None:
    """The version of the plugin pack this process was invoked from: the pack the harness pinned
    when it loaded the plugin, which a long-lived session keeps after a release lands (#7185).
    take() names it when it forwards; an unforwarded run sits in the pack still. None outside a
    versioned cache pack — a checkout, or a script the launcher resolved."""
    if named := os.environ.get("STEERING_PLUGIN_FROM"):
        return named
    try:
        mine = Path(sys.modules["__main__"].__file__).resolve()
    except (AttributeError, TypeError, OSError):
        return None
    pack = _cache_pack(mine)
    return pack.name if pack is not None else None


def newer(release: str, mine: str) -> bool:
    """Whether release names a version newer than mine (#7185); False when either names none —
    a tell against an unreadable release states no version worth acting on."""
    def keyed(v: str) -> tuple[int, ...] | None:
        parts = v.split(".")
        if not parts or not all(p.isdigit() for p in parts):
            return None
        try:
            return tuple(int(p) for p in parts)
        except ValueError:
            return None  # isdigit admits numerals int rejects, and Python caps long digit strings
    a, b = keyed(release), keyed(mine)
    return a is not None and b is not None and a > b
