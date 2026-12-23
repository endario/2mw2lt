#!/usr/bin/env python3
"""A person's yes to one delete (#14547, documentation/steering/236).

Run as a UserPromptSubmit hook, it takes the line `delete <path>`, typed as the whole prompt in the session whose ask
about that path stands, as the yes. The delete guard spends a yes through `spend`. Coordination decides both: this
only carries them, each in one attempt inside its hook's time.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import python_floor  # noqa: E402
python_floor.hook(blocking=False)  # an exit 2 here would erase the person's prompt

import hashlib
import json
import os
import re
import shlex
import subprocess
import threading
import uuid
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

from delete_danger import HOST, named  # noqa: E402

LINE = re.compile(rf"delete (?:({HOST.pattern}):)?(/[^\r\n]+)")
WAIT_SECONDS = 3.0   # for the answer, inside the hook's registered five
# The refusals after which the person is asked, or asked again.
_ASK = {"delete-yes-absent", "delete-yes-spent", "delete-yes-expired", "delete-yes-elsewhere"}
# The harnesses measured to show the plugin's hook a prompt. Antigravity's converter knows no such event (plans/12414, 0b-I1).
_PROMPTED = {"claude", "codex", "zcode", "devin"}


def within(seconds: float, send: Callable):
    """What send answers inside seconds, or what it raised; TimeoutError past them. A thread, since a lookup that
    blocks takes no signal, and a daemon, so the hook ends without it."""
    got: list = []

    def run() -> None:
        try:
            got.append((send(), None))
        except BaseException as error:  # noqa: BLE001 - handed to the caller
            got.append((None, error))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    if not got:
        raise TimeoutError(f"no answer in {seconds:.1f}s")
    value, error = got[0]
    if error is not None:
        raise error
    return value


def enrolled(payload: dict) -> tuple[str, dict] | None:
    """The name and record this conversation is enrolled under here: its own, never a lone record's."""
    import ack
    from local_workspace import workspace_root
    psession = payload.get("session_id")
    if not isinstance(psession, str) or not psession:
        return None
    try:
        ws = workspace_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or os.getcwd()), timeout=WAIT_SECONDS)
    except subprocess.CalledProcessError:   # in no repository
        return None
    return next(((name, rec) for name, rec in ack.records(ws).items()
                 if psession in (rec.get("provider_session"), rec.get("thread"))), None)


def types(record: dict) -> bool:
    """Whether the session's harness shows this hook what a person types."""
    return record.get("provider") in _PROMPTED


def how(path: str, typed: bool, host: str | None = None) -> str:
    """Where the person answers."""
    line = f", or by typing `delete {named(host, path)}` as their whole prompt in this session" if typed else ""
    return f"The team's owner answers on the desk or the phone{line}."


def asking(session: str, path: str, host: str | None = None) -> str:
    """The command that asks a person, whole."""
    from verb_help import _invocation
    body = json.dumps({**({"host": host} if host else {}), "path": path, "why": "<why>"}, ensure_ascii=False)
    return f"printf %s {shlex.quote(body)} | {_invocation('delete_ask', None)} {shlex.quote(session)} --json-file -"


def spend(path: str, payload: dict, host: str | None = None) -> str | None:
    """None once a person's yes to the path is spent on this call; otherwise what is said after the refusal."""
    import session_routes
    found = enrolled(payload)
    if found is None:
        return "A person may allow it once this session is connected (/2mw2lt:connect)."
    session, record = found
    call = payload.get("tool_use_id")
    call = call if isinstance(call, str) and call else uuid.uuid4().hex
    key = hashlib.sha256("\n".join(("delete", session, str(record.get("epoch")), call, named(host, path))).encode()).hexdigest()[:32]
    try:
        session_routes.spend_delete(session, record["token"], path, key, WAIT_SECONDS, host)
        return None
    except session_routes.Refused as e:
        if e.code in _ASK:
            return (f"{'' if e.code == 'delete-yes-absent' else _sentence(e) + ' '}A person may allow it. Put your reason in place of <why> and ask: "
                    f"`{asking(session, path, host)}` Then run the delete again.")
        if e.code == "delete-yes-awaited":
            return f"{_sentence(e)} {how(path, types(record), host)} Then run the delete again."
        if e.code.startswith("delete-"):
            return _sentence(e)
        raise


def _sentence(e) -> str:
    said = e.title or str(e)
    return said if said.endswith((".", "!", "?")) else said + "."


def typed(payload: dict) -> str | None:
    """What the session is told of a prompt that is the line; None for any other prompt, and for the line where no
    ask of it stands."""
    prompt = payload.get("prompt")
    line = LINE.fullmatch(prompt.strip()) if isinstance(prompt, str) else None
    # Devin names what sent a prompt; any but its person is none.
    if line is None or payload.get("source", "user") != "user" or os.path.normpath(line[2]) != line[2]:
        return None
    host, path = line.groups()
    import session_routes

    def say() -> str | None:
        found = enrolled(payload)
        if found is None:
            return None
        session_routes.allow_delete(found[0], found[1]["token"], path, uuid.uuid4().hex, WAIT_SECONDS, host)
        return f"2mw2lt: the person allowed one delete of {named(host, path)}. Run it again, alone, within the hour."

    try:
        return within(WAIT_SECONDS, say)
    except session_routes.Refused as e:
        return None if e.code == "delete-ask-absent" else f"2mw2lt: that line did not allow the delete: {_sentence(e)}"
    except (Exception, SystemExit) as e:
        return f"2mw2lt: whether that line allowed the delete is not known ({e}). Run the delete again; if it is refused, ask the person to type the line again."


def main(argv: list[str]) -> int:
    from verb_help import error, help_requested, script_help
    if help_requested("delete_yes", argv, bare=False):
        print(script_help("delete_yes"))
        return 0
    if argv not in ([], ["--provider", "zcode"]):
        return error("delete_yes", f"unexpected arguments: {' '.join(argv)}")
    try:
        payload = json.load(sys.stdin)
        said = typed(payload) if isinstance(payload, dict) else None
    except Exception:
        return 0
    if said:
        print(json.dumps({"additionalContext": said} if argv else
                         {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": said}}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
