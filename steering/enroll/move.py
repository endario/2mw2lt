#!/usr/bin/env python3
"""`move.py [--provider <harness>] [--provider-session <id>] [--retry=<id>] <session> background|foreground`:
move this session by its own word (#12348). `background` moves a conversation out of its VS Code tab into a
2mw2lt pane on this machine, never Claude Code's own background sessions; `foreground` stops its pane and
hands it back to its own home, for the person to resume in a VS Code tab.

Either is a `rehome` of the session itself, sent on its own token and naming no account, so the door
keeps the one the session spends; `foreground` is a move by hand. The door's answer is printed, or its
refusal, whole."""
from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from connect import Refused, speaker_flags, speaking_as  # noqa: E402
from door import occurrence, retry_args  # noqa: E402
from local_workspace import required_workspace_root  # noqa: E402
from verb_help import error, help_requested, script_help  # noqa: E402

# The rehome's value for each form (`parseRehome` with the account left to the door), the reason Go keeps
# on the act's row, and where the form takes the conversation.
VALUE = {"background": "", "foreground": "by hand"}
# The exit when the door's answer was lost, so the act may have been registered: the module says so rather
# than "not moved".
UNSENT = 3
REASON = {"background": "moved to a 2mw2lt pane by its own verb", "foreground": "moved back to a VS Code tab by its own verb"}
WHERE = {"background": "to a 2mw2lt pane", "foreground": "out of its 2mw2lt pane, back to a VS Code tab"}


def body(session: str, form: str) -> dict:
    """The `rehome` act a form sends: the session itself, on the account it spends, by hand for `foreground`."""
    return {"kind": "rehome", "to": session, "value": VALUE[form], "reason": REASON[form]}


def _refused(session: str, e) -> str:
    """A refusal as the door gave it, whole; one that only connecting again or a newer plugin repairs
    says so."""
    import refusal
    import session_routes
    if (stale := session_routes.unrepairable(e, session)) is not None:
        return stale
    if e.code in session_routes.INVALID_TOKEN:
        return refusal.reconnect(f"{session}'s token is not valid: {e}")
    return str(e)


def move(session: str, token: str, form: str, key: str) -> int:
    """Sends the form's act under `key` and prints what the door answered."""
    import refusal
    import session_routes
    try:
        answer = session_routes.write("/actions", body(session, form), key, session_routes.SESSION_CARRIER, token)
    except session_routes.Refused as e:
        print(_refused(session, e))
        return 1
    except session_routes.Unsent as e:
        print(refusal.retry(str(e)))
        print(f"if it may have been registered, resend with --retry={key}")
        return UNSENT
    state = {"pending": "offered"}.get(answer.get("state"), answer.get("state") or "sent")
    print(f"moving {session} {WHERE[form]}: {answer.get('id', key)}, {state}")
    return 0


def main(argv: list[str]) -> int:
    if help_requested("move", argv):
        print(script_help("move"))
        return 0
    parsed = speaker_flags(argv)
    if parsed is None:
        return error("move", "malformed speaker flags")
    flags, args = parsed
    try:
        args, retry_id = retry_args(args)
    except ValueError as why:
        return error("move", str(why))
    if len(args) != 2 or args[1] not in VALUE or not args[0] or any(c.isspace() for c in args[0]):
        return error("move", "move takes a session and background or foreground")
    session, form = args
    ws = required_workspace_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()))
    try:
        session, token = speaking_as(ws, session, flags)
    except Refused as why:
        print(str(why))
        return 1
    key = retry_id or occurrence()
    print(f"id {key}", file=sys.stderr)
    return move(session, token, form, key)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
