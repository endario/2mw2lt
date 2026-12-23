#!/usr/bin/env python3
"""`delete_ask.py <session> --json-file <file | ->`: ask a person to allow one delete the guard refuses.

The body is `{"path", "why"}`, with `"host"` where ssh reaches the path on another. The path is judged with the guard's own code first: one it would pass, and one no person
may allow, are refused before anybody is asked (#14547, documentation/steering/236).
"""
from __future__ import annotations

import sys
from pathlib import Path

import json
import os
import subprocess
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ack  # noqa: E402
import delete_danger  # noqa: E402
import delete_guard  # noqa: E402
import delete_yes  # noqa: E402
from local_workspace import required_workspace_root  # noqa: E402
from verb_help import error, help_requested, script_help  # noqa: E402

SAID = 500   # what coordination takes of a why, and of the guard's danger


def unaskable(path: str, cwd: Path, host: str | None = None) -> tuple[str | None, str]:
    """(why the path is not one to ask a person about, the guard's danger)."""
    if not os.path.isabs(path) or os.path.normpath(path) != path or not path.isprintable():
        return "path is one absolute path, as the refusal names it", ""
    if host is not None and not delete_danger.HOST.fullmatch(host):
        return "host is one plain word, as ssh is given it", ""
    refusal = delete_guard.judged(path, cwd, os.environ.copy(), host)
    if refusal is None:
        return f"the guard lets a delete of {delete_danger.named(host, path)} through: run it, with nobody asked", ""
    if refusal.path is None:
        return f"no person's yes allows this one. {refusal.why}", ""
    if refusal.path != path:
        return f"{path} is {refusal.path} once its links are followed: ask about that path", ""
    return None, refusal.danger


def main(argv: list[str]) -> int:
    if help_requested("delete_ask", argv):
        print(script_help("delete_ask"))
        return 0
    if len(argv) != 3 or argv[1] != "--json-file" or not ack.valid_token(argv[0]) or argv[0].startswith("-"):
        return error("delete_ask", "delete_ask takes a session and --json-file <file> (or - for stdin)")
    session = argv[0]
    try:
        body = json.loads(sys.stdin.read() if argv[2] == "-" else Path(argv[2]).read_text())
    except (OSError, ValueError) as e:
        return error("delete_ask", f"the body is one JSON object: {e}")
    if not isinstance(body, dict) or set(body) - {"host"} != {"path", "why"} or not all(isinstance(v, str) for v in body.values()):
        return error("delete_ask", 'the body is {"path": …, "why": …}, and "host" for a path ssh reaches on another')
    why = " ".join(body["why"].split())
    if not why or why == "<why>" or len(why) > SAID:
        return error("delete_ask", f"why is your reason for the delete, 1 to {SAID} characters")
    path, host = body["path"], body.get("host")
    refused, danger = unaskable(path, Path.cwd(), host)
    if refused:
        print(f"nobody was asked: {refused}", file=sys.stderr)
        return 1
    import session_routes
    try:
        ws = required_workspace_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()))
        record = ack.records(ws).get(session)
        if record is None:
            print(f"nobody was asked: no stored token for {session}: /2mw2lt:connect first", file=sys.stderr)
            return 1
        need = session_routes.raise_need(record["token"], uuid.uuid4().hex, {
            "kind": "ask", "deletes": {**({"host": host} if host else {}), "path": path, "danger": " ".join(danger.split())[:SAID], "why": why}})
    except session_routes.Refused as e:
        print(session_routes.unrepairable(e, session) or f"refused: {e}", file=sys.stderr)
        if e.code == "delete-asked":
            print(delete_yes.how(path, delete_yes.types(record), host))
        return 1
    except (session_routes.Unsent, OSError, subprocess.SubprocessError) as e:
        print(f"whether a person was asked is not known ({e}): run this again", file=sys.stderr)
        return 1
    print(f"asked: {need['need']['id']}. {delete_yes.how(path, delete_yes.types(record), host)} Then run the delete again, alone.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
