"""The holder claim: the plugin's hooks module, not the model, holds this session's stream.

The module writes it and refreshes it every 60 s; connect and hold.py read it. A claim that is
missing, unreadable, someone else's or older than FRESH_S means the module is not live, and the
session keeps today's recipe (#3872 D2). Nothing in the daemon reads it.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

FRESH_S = 180

SAFE = re.compile(r"[A-Za-z0-9_-]{1,128}")

# Whether a session's process keeps the typed 2mw2lt tools it registered when it loaded the plugin,
# until the session is resumed or restarted (#11894). In Claude Code a session has gone on answering
# with an old pack's tools after an update, until it was resumed or restarted (the seat, 2026-12-06).
# ZCode restarts a running session's plugin server when the plugin updates. The rest ship no module
# and no server — hooks and skills — so they register none, and write no claim.
KEEPS_LOADED_TOOLS = {"claude": True, "codex": False, "opencode": False, "zcode": False,
                      "devin": False, "antigravity": False, "antigravity-cli": False}


def claim_path(ws: Path, psession: str) -> Path:
    if not SAFE.fullmatch(psession):
        raise ValueError("a provider session is a filename-safe token")
    return Path(ws) / ".claude" / "steering-holders" / f"{psession}.json"


def connect_path(ws: Path, psession: str) -> Path:
    """Where connect records that it bound this session, for the module to start its hold from."""
    return claim_path(ws, psession).with_suffix(".connect")


def mark_connected(ws: Path, psession: str, now: float | None = None) -> None:
    try:
        path = connect_path(ws, psession)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_text(repr(time.time() if now is None else now))
    except (OSError, ValueError):
        pass  # the module still starts on the command it recognises, or within its next refresh


def connected_at(ws: Path, psession: str) -> float | None:
    try:
        return float(connect_path(ws, psession).read_text())
    except (OSError, ValueError):
        return None


def fresh(ws: Path, psession: str, now: float | None = None) -> bool:
    try:
        claim = json.loads(claim_path(ws, psession).read_text())
        at = float(claim["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return claim.get("provider_session") == psession and \
        0 <= (time.time() if now is None else now) - at <= FRESH_S


def holds(ws: Path, psession: str, now: float | None = None) -> bool:
    """Whether the plugin's module holds this session's stream: its claim is fresh and it has not let
    the stream go for the session to hold itself, as it does where its frames tool goes unanswered
    past it (#11390)."""
    hold = state(ws, psession, now)
    return fresh(ws, psession, now) and not (hold is not None and hold.get("state") == "stopped" and hold.get("arm"))


def state(ws: Path, psession: str, now: float | None = None) -> dict | None:
    """The plugin's own account of this session's hold, as its module last wrote it, while its
    claim is fresh; None when the plugin holds nothing for this session (#5641)."""
    if not fresh(ws, psession, now):
        return None
    try:
        hold = json.loads(claim_path(ws, psession).read_text()).get("hold")
    except (OSError, ValueError, AttributeError):
        return None
    return hold if isinstance(hold, dict) else None


# A live module rewrites its claim every 60 s, idle or not, and a suspended process's rewrites
# it on waking; one untouched this long names a process that is gone.
ABANDONED_S = 24 * 3600


def sweep(ws: Path, keep: str | None, now: float | None = None) -> None:
    """Remove the claims, and connect's records beside them, of sessions that are over: released
    (`at: 0`, the module having no delete) or abandoned. Never `keep`'s, never a fresh one; best
    effort, so a file that vanishes or refuses is left to the next connect (#7829)."""
    now = time.time() if now is None else now
    try:
        paths = list((Path(ws) / ".claude" / "steering-holders").glob("*.json"))
    except OSError:
        return
    for path in paths:
        if path.stem == keep or not SAFE.fullmatch(path.stem):   # ledgers and bindings carry a dot
            continue
        try:
            seen = path.stat()
            try:
                at = float(json.loads(path.read_text())["at"])
            except (ValueError, KeyError, TypeError):
                at = seen.st_mtime   # unreadable may be mid-write: judged by when it was written
            if at != 0 and now - at < ABANDONED_S:
                continue
            # A module that rewrote the claim since it was read is alive: leave its write alone.
            now_st = path.stat()
            if (now_st.st_ino, now_st.st_mtime_ns) != (seen.st_ino, seen.st_mtime_ns):
                continue
            # The record first: a sweep cut short leaves the claim, which the next one finds.
            connect_path(ws, path.stem).unlink(missing_ok=True)
            path.unlink()
        except OSError:
            pass


def _at(t: object) -> str:
    try:
        return time.strftime("%H:%M:%SZ", time.gmtime(float(t)))   # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"


def said(hold: dict) -> str:
    """One line for the session: holding (which hold, since when), retrying (attempt, the last
    refusal, the next try), stopped (why, and the remedy), or starting."""
    s = hold.get("state")
    if s == "holding":
        return f"The 2mw2lt plugin holds this session's stream: hold {hold.get('hold')}, admitted at {_at(hold.get('since'))}."
    if s == "retrying":
        return (f"The 2mw2lt plugin is retrying this session's hold: attempt {hold.get('attempt')}, "
                f"last refused: {hold.get('refusal')}; next try at {_at(hold.get('next_at'))}. Arm no hold yourself.")
    if s == "stopped":
        return (f"The 2mw2lt plugin stopped holding this session's stream: {hold.get('refusal')}. "
                f"To repair it, {hold.get('remedy')}.")
    return "The 2mw2lt plugin is starting this session's hold."


# How long after connect the module may take to start its hold before that is said as a fault: it
# reacts to the connect command at once, and to the connect record within its 60 s refresh.
START_S = 75


def unstarted(ws: Path, psession: str, now: float | None = None) -> str | None:
    """With a live module that has started no hold since connect asked it to: why, and the remedy."""
    if not fresh(ws, psession, now) or state(ws, psession, now) is not None:
        return None
    at, now = connected_at(ws, psession), time.time() if now is None else now
    if at is None:   # never connected here, or a module from before connect's record: nothing to judge
        return None
    if now - at < START_S:
        return f"The 2mw2lt plugin is starting this session's hold, asked by connect at {_at(at)}. Arm no hold yourself."
    return (f"The 2mw2lt plugin's module started no hold after connect at {_at(at)}. Run connect.py --current "
            "again; if it still starts none, restart or --resume this process so the module reloads. "
            "Arm no hold yourself.")


def describe(ws: Path, psession: str) -> str | None:
    """`hold.py --plugin-state <provider session>`: the line above, why a live module holds nothing,
    or nothing when the plugin's module is not live for this session."""
    hold = state(ws, psession)
    return said(hold) if hold is not None else unstarted(ws, psession)


def registered(ws: Path, psession: str) -> str | None:
    """The version of the pack the session's module registered from, as its fresh claim names it
    (#11894); None without a fresh claim that names one."""
    if not fresh(ws, psession):
        return None
    try:
        version = json.loads(claim_path(ws, psession).read_text()).get("module")
    except (OSError, ValueError, AttributeError):
        return None
    return version if isinstance(version, str) and version else None


def stale(ws: Path, psession: str, provider: str | None) -> str:
    """Why a session's typed 2mw2lt tools are not the installed plugin's, or "" (#11894).

    A process registers a plugin's tools when it loads it, and a session begun before an update
    has gone on answering with the older tools, however current the scripts its pinned skill text
    is forwarded to (#7185), until the session is resumed or restarted. The claim's `module` is
    the version the session's own module registered from. It is behind when the newest complete install the harness records
    is newer than it and no recorded complete install still names it: a pack another scope holds
    is the one that process means to run, and a resumed session loads it again. A run that pins
    its install, an unreadable record and a harness that reloads its tools say nothing."""
    if not KEEPS_LOADED_TOOLS.get(provider or "") or os.environ.get("STEERING_PLUGIN_PIN"):
        return ""
    import current
    loaded, installed = registered(ws, psession), current.installed()
    if not loaded or not installed or loaded in installed or not current.newer(installed[0], loaded):
        return ""
    return (f"; this session's module registered from {loaded} while {installed[0]} is installed, so its "
            f"typed 2mw2lt tools stay {loaded}'s until the session is resumed or restarted; until then "
            f"the Python clients under steering/enroll (verb.py, say.py, lease.py, checkpoint.py, "
            f"timer.py) take the installed plugin's code")


def note(ws: Path, psession: str | None, provider: str | None = None,
         plugin_root: Path = Path(__file__).resolve().parent.parent.parent) -> str:
    """What the `plugin:` line adds about the plugin's module: with a fresh holder claim the model
    arms no hold of its own (#3872 D2). Without one, a Claude session of a plugin that ships a
    module says so, because a process fetched its plugins when it started and never loads a module
    that arrived after (#4551). With one from a pack older than the installed plugin, that is said
    first: the line names the scripts' version, which is not the session's tools'."""
    if not psession:
        return ""
    if fresh(ws, psession) and not holds(ws, psession):
        # The module let the stream go because the frames tool went unanswered past it (#11390): its
        # claim stays fresh, and the session holds its own stream.
        return (f"{stale(ws, psession, provider)}; the plugin cannot read this session's frames here "
                f"({(state(ws, psession) or {}).get('refusal')}), so arm a hold")
    if fresh(ws, psession):
        return f"{stale(ws, psession, provider)}; the plugin holds this session's stream, so arm no hold" + (
            "; read frames with the plugin's frames tool" if provider == "zcode" else "")
    if provider == "zcode":
        return ("; the plugin's frames server holds no stream here yet (it starts with the "
                "session: restart it if the plugin was installed after), so arm no hold")
    if provider == "claude" and (plugin_root / "mods.json").is_file():
        return ("; the plugin's module holds no stream here (this process may have started before the "
                "plugin gained it: restart it or --resume), so arm a hold")
    return ""
