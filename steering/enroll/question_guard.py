#!/usr/bin/env python3
"""Refuse the seat the harness's own question dialog.

A turn waiting at that dialog reads no frame, so one raised by the seat stalls the fleet (the owner's
request, 2026-12-08). A PreToolUse hook on the question tools. A
worker keeps the dialog: it stalls only itself, and the brain answers it (doc 212).

Claude Code's `askUserQuestionTimeout` can close an unanswered dialog, but it is the person's own
user setting, never set here. When the hook cannot tell who holds the seat it lets the call through.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import python_floor  # noqa: E402
python_floor.hook(blocking=True)  # PreToolUse: an exit 2 refuses the tool call

import json
import signal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import app_hook  # noqa: E402
import connect  # noqa: E402
import door  # noqa: E402
import seat_section  # noqa: E402
from verb_help import help_requested, script_help  # noqa: E402

REFUSAL = ("refused: this session holds the seat, and a turn waiting at a question dialog reads no frame, so the "
           "fleet waits with it. Tell the owner on the Direct line with mcp__2mw2lt__say or lease.py post "
           "/steering/brain/reply where that tool is absent, or put a choice on their Needs You (verb.py ask <your session> 'json {...}', "
           "the brain skill's \"Ask the owner\"). Then carry on with everything the answer does not block.")


# Seconds for the whole answer: a seat read retries past the hook's own timeout in hooks.json, and a
# killed hook records nothing.
BUDGET = 6.0


class Late(BaseException):
    """The budget ran out. A BaseException, so no retry's `except` along the way takes it."""


def _late(*_):
    raise Late


def verdict(payload: dict) -> str | None:
    """The sentence that refuses the question, or None to let it through."""
    session = payload.get("session_id")
    if not isinstance(session, str) or not session:
        return None
    ws = connect.required_workspace_root(connect.project_dir(), timeout=2.0)  # bound: leave time inside the ten-second hook budget
    # Only a record naming this session: the clients' lone-record fallback would lend a stranger the seat.
    if connect.minted_name(connect.records(ws), session) is None:
        return None
    was = signal.signal(signal.SIGALRM, _late)
    signal.setitimer(signal.ITIMER_REAL, BUDGET)
    try:
        return REFUSAL if seat_section.holds({"--provider-session": session}) else None
    except Late:
        door.record("question_guard", f"let through: the seat read did not answer within {BUDGET:g}s", ws)
        return None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, was)


def main(argv: list[str]) -> int:
    if help_requested("question_guard", argv, bare=False):
        print(script_help("question_guard"))
        return 0
    try:
        raw = json.load(sys.stdin)
        why = verdict(app_hook.claude(raw)) if isinstance(raw, dict) else None
    except (Exception, SystemExit) as e:  # a checkout that is no workspace exits rather than raises
        print(f"question_guard: let through, could not tell ({type(e).__name__}: {e})", file=sys.stderr)
        return 0
    return app_hook.refuse(raw, why) if why else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
