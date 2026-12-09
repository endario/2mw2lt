#!/usr/bin/env python3
"""Point a Codex turn at its frames mid-turn, from the plugin's PostToolUse hook (#12043, slice 7).

A pointer the agent queues while a thread is busy runs only when the open turn ends. A trusted
PostToolUse hook's additionalContext reaches the turn's next model request, so after each tool call
this asks the agent whether frames wait for the thread that the turn has not yet been pointed at,
and hands the agent's note to the model. It is an earlier path only: whatever fails here prints
nothing, and the queued pointer still runs when the turn ends.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import python_floor  # noqa: E402
python_floor.hook(blocking=False)  # PostToolUse: an exit 2 would replace the tool's result

import json  # noqa: E402
import urllib.request  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ack  # noqa: E402
import verb_help  # noqa: E402
from local_workspace import agent_request, workspace_root  # noqa: E402

# The harnesses whose sessions read their frames by tool and whose open turn a pointer cannot steer, as
# the registry declares them: one a prompt steers mid-turn (prompt-steering) is pointed at once, with no
# note. Another harness that sets PLUGIN_ROOT runs this hook too, and its enrolments are not this note's
# to point.
BY_TOOL = frozenset(e["name"] for e in json.loads(
    (Path(__file__).resolve().parents[1] / "harness_identity.json").read_text())["harnesses"]
    if "frames-by-tool" in e.get("can", ()) and "prompt-steering" not in e.get("can", ()))

# A hook runs after every tool call and holds the turn while it runs; the agent is on loopback. Each of
# the three waits (the workspace, the agent's port, its answer) gets this, under the hook's 3 s.
TIMEOUT = 0.8


def note(hook: dict) -> str | None:
    """The agent's note for this hook's turn, or None."""
    thread, turn, cwd = hook.get("session_id"), hook.get("turn_id"), hook.get("cwd")
    if not (isinstance(thread, str) and thread and isinstance(cwd, str) and cwd):
        return None
    try:
        ws = workspace_root(Path(cwd), timeout=TIMEOUT)
    except Exception:
        return None
    mine = [rec for rec in ack.records(ws).values()
            if rec.get("provider_session") == thread and rec.get("provider") in BY_TOOL]
    if not mine:
        return None   # no session here that reads by tool enrolled this thread: not 2mw2lt's to point
    req = agent_request(ws, "/steering/codex/pending",
                        {"session": mine[0]["session"], "thread": thread, "turn": turn if isinstance(turn, str) else ""},
                        timeout=TIMEOUT)
    if req is None:
        return None
    req.add_header("X-Steering-Session", mine[0]["token"])
    # Never a proxy's: a Mac's system proxy captures loopback.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=TIMEOUT) as r:
            answer = json.loads(r.read())
    except Exception:
        return None   # the agent logs its own refusals
    text = answer.get("text") if isinstance(answer, dict) and answer.get("point") is True else None
    return text if isinstance(text, str) and text else None


def main() -> int:
    if verb_help.help_requested("codex_pending", sys.argv[1:], bare=False):
        print(verb_help.script_help("codex_pending")); return 0
    try:
        hook = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    text = note(hook) if isinstance(hook, dict) else None
    if text:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
