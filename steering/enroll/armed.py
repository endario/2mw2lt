#!/usr/bin/env python3
"""The re-arm: a Claude Code `Stop` hook that refuses a turn ending with no hold armed (#1506).

A Claude Code session is reachable only while it holds its own stream. `opencode.py` and
`codex.py` each define `deliver`, so the daemon can push into those; `agent.py` has no
equivalent, and there is no socket, pipe or watch by which anything outside can wake an idle
one. So a turn that ends without re-arming takes the session off the board silently, and
nothing but the session itself is in a position to notice.

The skill says to re-arm every time. That is a rule the model has to remember at the moment it
is finishing and least likely to, and four of eleven sessions did not on 2026-09-20. A `Stop`
hook is where the rule can be enforced rather than recalled: `{"decision": "block", "reason": …}`
refuses the stop and hands the reason to the model, which keeps working. That is the shape this
repository probed against a real harness rather than the one the reference also documents
(doc 18 §12a, `steering/test/fixtures/claude-stop-probe-2.1.259.ndjson`).

**Everything uncertain answers by letting the turn end.** A session that is not enrolled, a
workspace that cannot be read, a harness that does not say which session it is — none of those
is evidence the session is dark, and blocking on one would wedge a turn for a session steering
never expected to hold anything. The cost of the two mistakes is not symmetric: a missed block
loses one session until someone looks, a wrong block costs every turn in every workspace.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
import python_floor  # noqa: E402
python_floor.hook(blocking=False)  # Stop: an exit 2 would loop the turn

import json
import os
import shlex

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import app_hook  # noqa: E402
import holder  # noqa: E402
import hooks  # noqa: E402
import verb_help  # noqa: E402
from connect import minted_name, records  # noqa: E402
from hold import holding  # noqa: E402
from local_workspace import workspace_root  # noqa: E402

DONE = 0    # every answer is exit 0; what the turn does is said on stdout


def already_blocked(hook: dict) -> bool:
    """That this stop is already a hook's continuation, so the refusal has been made.

    The one loop-breaker, and it needs no second: the probe recorded `stop_hook_active` false
    on the first stop of a turn and true on the stop that followed the block (doc 18 §12a), and
    the harness caps consecutive blocks besides. An earlier version of this file kept its own
    per-turn marker, which bought nothing and left a file per refused turn.
    """
    return bool(hook.get("stop_hook_active"))


def reason(session: str, ws: Path) -> str:
    """What the model is told, which is the whole of what it gets: one runnable command.

    Spelled out because the two ways this goes wrong are both ways of appearing to comply —
    a shell `&`, which backgrounds a process the harness is not watching and does not wake the
    session, and a foreground hold, which never returns.

    Named through the workspace launcher when one is installed, so a plugin update between this
    block and the model actually running the command does not hand it a path a surviving cache
    dir keeps alive but no longer current (#1875 round 3) — the same class this PR removes from
    every skill and the daemon's own notice. `HERE/hold.py` stays the fallback for a workspace
    the launcher is not (yet) installed in, so the block itself never depends on it.
    """
    launcher = hooks.launcher_path(ws)
    if launcher.is_file():
        cmd = (f'{hooks.PYTHON_FORM} {shlex.quote(str(launcher))} exec hold --until-event '
               f'{shlex.quote(session)}')
    else:
        cmd = (f'{hooks.PYTHON_FORM} {shlex.quote(str(HERE / "hold.py"))} --until-event '
               f'{shlex.quote(session)}')
    return (f"This turn would end with no hold armed, and a Claude Code session is reachable "
            f"only while it holds its own stream: nothing outside it can wake it again. Arm "
            f"one now, then finish:\n\n  {cmd}\n\n"
            f"Run it as a background command — in Claude Code, Bash with run_in_background "
            f"true. A shell `&` inside a Bash call is not the same thing: it detaches the "
            f"process from the harness, so its output never wakes the session and the hold is "
            f"no use to you. Do not run it in the foreground either; it does not return.\n\n"
            f"If you are leaving instead — the brain released you, or your work is done and "
            f"nothing is left for you — run /2mw2lt:disconnect. It ends this session's "
            f"enrolment, and this hook stops asking.")


def main() -> int:
    argv = sys.argv[1:]
    if verb_help.help_requested("armed", argv, bare=False):
        print(verb_help.script_help("armed")); return 0
    if argv:
        return verb_help.error("armed", f"unexpected arguments: {' '.join(argv)}")
    try:
        raw = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return DONE
    hook = app_hook.claude(raw) if isinstance(raw, dict) else raw
    if not isinstance(hook, dict) or already_blocked(hook):
        return DONE
    psession = hook.get("session_id")
    if not isinstance(psession, str) or not psession:
        return DONE
    try:
        # `CLAUDE_PROJECT_DIR` over the payload's cwd, as `observe.py` and `readout.py` anchor:
        # a session whose cwd has left the project reaches a different common root, finds no
        # record there, and would be let go every turn while dark.
        anchor = os.environ.get("CLAUDE_PROJECT_DIR") or hook.get("cwd") or os.getcwd()
        # bound: workspace lookup inside the Stop hook with its own budget; a miss lets the turn end without asking for a hold
        ws = workspace_root(Path(anchor), timeout=2.0)
        # The enrolment minted for *this* provider session, and no other. `own_enrolment` would
        # fall back to a name the workspace holds for somebody else, which in a workspace with
        # more than one session refuses a stranger's turn and names another session's hold.
        rows = records(ws)
        session = minted_name(rows, psession)
    except Exception:
        return DONE   # not a workspace, or not a session steering knows: nothing is owed
    if not session:
        return DONE
    provider = minted_provider(rows, session)
    # A hold is owed only where ending the turn takes the session's own stream dark: an
    # injected reach is woken through its host, and `hold.py` refuses it the hold it would
    # arm, so demanding one would wedge every turn's end for a debt no act can settle.
    # The plugin's module holding the stream is a hold too, and asking this session for a
    # second one is refused by the daemon as another carrier (#5334).
    hold = owes_hold(provider) and not (holder.holds(ws, psession) or holding(ws, session))
    announce = owed_announce(ws, session, provider)
    if hold:
        why = reason(session, ws) + (f"\n\n{announce['why']}" if announce else "")
    elif announce:
        why = announce["why"]
    else:
        return DONE
    json.dump(app_hook.stop(raw, why), sys.stdout)
    return DONE


def minted_provider(taken: dict[str, dict], session: str) -> str:
    """The harness the named session's own record says it enrolled as."""
    return (taken.get(session) or {}).get("provider") or ""


def owed_announce(ws: Path, session: str, harness: str) -> dict | None:
    """The announce this session's Stop owes (doc 203 D5, D6, D9), or None: one bounded ask of the
    due read on the session's own enrolment, blocked only where the harness the session enrolled as
    can have a turn's end refused — the registry's own declaration, generated beside this pack, not
    a name test. Every stand-down in D8 answers None: no answer within the bound, a refused or
    malformed one, no enrolment token, a harness without the gate, or an answer that is not a
    block. The hold is asked first and the announce second by the caller, one reason when both are
    owed (D10)."""
    import json as _json
    import ack
    import session_routes
    if not gated_harness(harness):
        return None
    try:
        token = _json.loads(ack.token_path(ws, session).read_text())["token"]
    except (OSError, ValueError, KeyError):
        return None
    try:
        answer = session_routes.due_now(session, token, 1.5)
    except Exception:
        return None   # no answer in the bound, a dead door, a refusal: the turn ends (D8)
    if not isinstance(answer, dict) or answer.get("answer") != "block" or not answer.get("why"):
        return None
    # The daemon's why carries the runnable line as `verb …`; only this hook knows where the
    # workspace's stable launcher is, so only it spells the command (D9).
    launcher = hooks.launcher_path(ws)
    if launcher.is_file():
        answer["why"] = answer["why"].replace("\n  verb ",
                                              f"\n  {hooks.PYTHON_FORM} {shlex.quote(str(launcher))} exec verb ")
    return answer


def registered(harness: str) -> dict | None:
    """The named harness's generated registry row, or None: a name the registry does not hold,
    and the file unreadable, both read as the harness saying nothing."""
    try:
        named = json.loads((HERE.parent / "harness_identity.json").read_text())
    except (OSError, ValueError):
        return None
    return next((h for h in named.get("harnesses", []) if h.get("name") == harness), None)


def gated_harness(harness: str) -> bool:
    """Whether the registry declares that harness's Stop hook can refuse a turn's end (doc 203
    D6), read from the generated identity data rather than a name test."""
    return bool((registered(harness) or {}).get("turn_end_gate"))


def owes_hold(harness: str) -> bool:
    """Whether a turn ending with nothing holding can strand this session's harness, from the
    same generated data: only a held-stream session goes dark without a hold. A name the
    registry does not know — or none recorded, an enrolment from before providers were minted —
    is asked as before: those enrolments were all held streams' (#9781, C9)."""
    found = registered(harness)
    return found is None or found.get("delivery") == "held-stream"


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:       # a hook that raises must not be the reason a turn cannot end
        sys.exit(DONE)
