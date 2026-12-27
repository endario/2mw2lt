#!/usr/bin/env python3
"""Refuse the seat the harness's own dialogs.

A turn waiting at one reads no frame, so one raised by the seat stalls the fleet (the owner's request,
2026-12-08, #12276). It runs as a PreToolUse hook on the tools the harness registry declares as
dialogs, a question or plan mode, whose end is an approval; and as a PermissionRequest hook, whose
deny ends a permission dialog at once and lets the turn go on. A worker keeps every dialog: it stalls
only itself, and the brain answers it (doc 212).

Claude Code's `askUserQuestionTimeout` can close an unanswered dialog, but it is the person's own
user setting, never set here. The workspace's deciding hook, decide.py, gives the same denial before it
asks the desk, so a seat is covered by either (#14963). When the hook cannot tell who holds the seat it lets the call through.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import python_floor  # noqa: E402
# PermissionRequest too, where an exit 2 is no refusal of the call: below the floor every dialog goes through.
python_floor.hook(blocking=False)

import json
import signal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import app_hook  # noqa: E402
import connect  # noqa: E402
import door  # noqa: E402
import machine_harness  # noqa: E402
import seat_section  # noqa: E402
from verb_help import help_requested, script_help  # noqa: E402

WAITS = "refused: this session holds the seat, and a turn waiting at {} reads no frame, so the fleet waits with it. "
REFUSAL = (WAITS.format("a question dialog") +
           "Tell the owner on the Direct line with mcp__2mw2lt__say or lease.py post "
           "/steering/brain/reply where that tool is absent, or put a choice on their Needs You (verb.py ask <your session> 'json {...}', "
           "the brain skill's \"Ask the owner\"). Then carry on with everything the answer does not block.")
REFUSALS = {
    "question": REFUSAL,
    "plan": WAITS.format("plan mode's approval") + (
        "Work without plan mode: put a plan the owner should see on the Direct line (mcp__2mw2lt__say, or lease.py post "
        "/steering/brain/reply where that tool is absent), and carry on. A person who put this session in plan mode takes "
        "it out at its terminal."),
    "permission": WAITS.format("a permission dialog") + (
        "Hand the call to a worker, or ask the owner for a standing allow rule (verb.py ask <your session> 'json {...}'), "
        "and carry on with everything that does not need it."),
}


# Seconds for the whole answer: a seat read retries past the hook's own timeout in hooks.json, and a
# killed hook records nothing.
BUDGET = 6.0


class Late(BaseException):
    """The budget ran out. A BaseException, so no retry's `except` along the way takes it."""


def _late(*_):
    raise Late


def kind(payload: dict) -> str | None:
    """What the dialog this hook was called before asks: `permission`, or a declared dialog tool's kind."""
    if payload.get("hook_event_name") == "PermissionRequest":
        return "permission"
    return machine_harness.dialog_kind(payload.get("tool_name"))


def verdict(payload: dict) -> str | None:
    """The sentence that refuses the dialog, or None to let it through."""
    asks = kind(payload)
    session = payload.get("session_id")
    if asks is None or not isinstance(session, str) or not session:
        return None
    ws = connect.required_workspace_root(connect.project_dir(), timeout=2.0)  # bound: leave time inside the ten-second hook budget
    # Only a record naming this session: the clients' lone-record fallback would give a stranger the seat.
    if connect.minted_name(connect.records(ws), session) is None:
        return None
    was = signal.signal(signal.SIGALRM, _late)
    signal.setitimer(signal.ITIMER_REAL, BUDGET)
    try:
        return REFUSALS[asks] if seat_section.holds({"--provider-session": session}) else None
    except Late:
        door.record("question_guard", f"let {asks} through: the seat read did not answer within {BUDGET:g}s", ws)
        return None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, was)


def refusal(raw: object) -> str | None:
    """`verdict` on a hook's own input, or None where it cannot tell."""
    try:
        return verdict(app_hook.claude(raw)) if isinstance(raw, dict) else None
    except (Exception, SystemExit) as e:  # a checkout that is no workspace exits rather than raises
        print(f"question_guard: let through, could not tell ({type(e).__name__}: {e})", file=sys.stderr)
        return None


def denial(why: str) -> dict:
    """A PermissionRequest's deny: Claude Code reads no exit 2 there as one (measured on 2.1.339). Codex
    and Devin are given the same object, unmeasured live."""
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                   "decision": {"behavior": "deny", "message": why}}}


def main(argv: list[str]) -> int:
    if help_requested("question_guard", argv, bare=False):
        print(script_help("question_guard"))
        return 0
    try:
        raw = json.load(sys.stdin)
    except ValueError as e:
        print(f"question_guard: let through, could not tell ({type(e).__name__}: {e})", file=sys.stderr)
        return 0
    why = refusal(raw)
    if not why:
        return 0
    if raw.get("hook_event_name") == "PermissionRequest":
        print(json.dumps(denial(why)))
        return 0
    return app_hook.refuse(raw, why)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
