#!/usr/bin/env python3
"""The `SessionStart` hook for `compact` and `clear` (doc 154 §8): hand the session back its latest
checkpoint at its epoch, the text the platform keeps (#6324 design §5), asked of the door once and
within `FETCH_TIMEOUT`. A door that cannot answer falls back to the pointer `checkpoint.py` left in
the workspace. What a hook adds to the context is capped at 10,000 characters, which a checkpoint's
8192 bytes and the framing stay within. It always exits 0: a hook never fails the start it is
attached to.

`--keep <session>` is the plugin's hooks module asking, at a compaction, for the line it adds to
the summariser's instructions (#3872 D5). It reads the same files, and answers even when it can
read none of them."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import python_floor  # noqa: E402
python_floor.hook(blocking=False)  # SessionStart and SessionEnd: a hook never fails them

import hashlib
import holder  # noqa: E402
import hooks  # noqa: E402
import json
import os
import subprocess
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

CAP = 10_000
FETCH_TIMEOUT = 3.0  # seconds; the session's start waits on it
SEAT_TIMEOUT = 1.5  # seconds for each of the seat's reads; the hook's own limit is 10, with the checkpoint's 3
REBUILD = "Rebuild what you need from your card, its pull request and its issue before acting."
CLEARED_FOR = 60  # seconds a clear's SessionEnd waits for the SessionStart that follows it


def _help_or_error() -> int | None:
    from verb_help import error, help_requested, script_help
    argv = sys.argv[1:]
    if help_requested("rebrief", argv, bare=False):
        print(script_help("rebrief")); return 0
    if len(argv) == 2 and argv[0] == "--keep" and not argv[1].startswith("-"):
        return None
    if argv:
        return error("rebrief", f"unexpected arguments: {' '.join(argv)}")
    return None


def _path(ws: Path, session: str) -> Path:
    return ws / ".claude" / "steering-checkpoints" / (hashlib.sha256(session.encode()).hexdigest()[:32] + ".json")


def remember(ws: Path, session: str, boundary: str, *, checkpoint: str | None = None, note: str | None = None) -> None:
    """Keep which checkpoint the platform just recorded, by its id, or the note URL of the pointer
    form, for this hook to point at."""
    import spool
    p = _path(ws, session)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    spool.write_atomic(p, json.dumps({**({"checkpoint": checkpoint} if checkpoint else {"note": note}),
                                      "boundary": boundary,
                                      "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}))


def _where(last: dict, session: str) -> str:
    """Where the last checkpoint is read: its note, or the command that prints its text."""
    if last.get("checkpoint"):
        return f"`{hooks.PYTHON_FORM} {HERE / 'checkpoint.py'} {session} read {last['checkpoint']}`"
    return last["note"]


def _session(payload: dict, records: dict[str, dict]) -> str | None:
    """The enrolment this provider session holds here: the one minted for it, or a lone record
    minted with none, which `ack.minted_for` accepts the same way."""
    mine = [n for n, r in records.items() if r.get("provider_session") == payload.get("session_id")]
    if mine:
        return mine[0]
    if len(records) == 1 and not next(iter(records.values())).get("provider_session"):
        return next(iter(records))
    return None


def _last(ws: Path, session: str) -> dict | None:
    try:
        last = json.loads(_path(ws, session).read_text())
    except (OSError, ValueError):
        return None
    return last if isinstance(last, dict) and (last.get("note") or last.get("checkpoint")) else None


def _cleared(ws: Path) -> Path:
    return ws / ".claude" / "steering-checkpoints" / "cleared"


def _took_clear(ws: Path) -> str | None:
    """The enrolment whose session was just cleared, when exactly one was: the new provider
    session holds no enrolment, so the `SessionEnd` before it said which one it was. Each
    marker is spent here, so a later clear is not told an earlier one's note."""
    now, fresh = time.time(), []
    for m in sorted(_cleared(ws).glob("*.json")) if _cleared(ws).is_dir() else []:
        try:
            rec = json.loads(m.read_text())
            m.unlink()
        except (OSError, ValueError):
            continue
        if now - rec.get("at", 0) <= CLEARED_FOR and isinstance(rec.get("session"), str):
            fresh.append(rec["session"])
    return fresh[0] if len(set(fresh)) == 1 else None


def context(payload: dict, ws: Path, records: dict[str, dict]) -> str | None:
    """What to add to the context after a compaction or a clear, or None. Nothing for a session
    steering does not enrol here, whose person has no card to be pointed at."""
    if payload.get("hook_event_name") == "SessionEnd":
        session = _session(payload, records) if payload.get("reason") == "clear" else None
        if session is not None:
            import spool
            d = _cleared(ws)
            d.mkdir(parents=True, exist_ok=True, mode=0o700)
            spool.write_atomic(d / f"{time.time_ns()}-{os.getpid()}.json",
                               json.dumps({"session": session, "at": time.time()}))
        return None  # a session ending is told nothing
    source = payload.get("source")
    if source == "clear":
        session = _took_clear(ws) if records else None
        if session is None:
            return None
        return (f"This is a new provider session after /clear of {session}: run /2mw2lt:connect before "
                "anything else. " + _handed(ws, session, records))
    session = _session(payload, records) if source == "compact" else None
    if session is None:
        return None
    token = (records.get(session) or {}).get("token")
    holds = _holds(session, token)
    # A live plugin module keeps the seat's rulings in the system prompt, which a compaction leaves
    # whole, so they are neither handed back nor pointed at again. ZCode's frames server writes the
    # same claim and composes no prompt; its hooks run no re-brief, and wiring one there needs another test.
    prompted = holds and holder.fresh(ws, str(payload.get("session_id") or ""))
    if holds and (brief := _brief(token, rulings=not prompted)) is not None:
        return "Your context was compacted. " + brief  # the platform's words, which name what they cut
    return _within("Your context was compacted. " + _handed(ws, session, records),
                   _rulings(session, token) if holds and not prompted else None)


def _within(handed: str, seat: tuple[str, str] | None) -> str:
    """The checkpoint, then the seat's rulings where the session holds the seat: in full where both
    stay within `CAP`, else the command that prints the rulings, so the checkpoint is never cut."""
    if seat is None:
        return handed
    full, pointer = seat
    whole = f"{handed}\n\n{full}"
    return whole if len(whole) <= CAP else f"{handed}\n\n{pointer}"


def _holds(session: str, token: str | None) -> bool:
    """Whether the door says this session holds the seat. Most sessions hold none, and one the door
    cannot answer for is handed what any session is."""
    if not token:
        return False
    import session_routes
    try:
        return session_routes.read_now("/seat", token, SEAT_TIMEOUT).get("holder") == session
    except (Exception, SystemExit):  # noqa: BLE001
        return False


def _brief(token: str | None, rulings: bool = True) -> str | None:
    """What the seat holds, as the platform words it (`GET /seat/brief`, doc 229), followed, with
    `rulings`, by the command for the decisions it leaves out; None where the door gives no text, as an
    older one does not, and the checkpoint stands in. The text is bounded by the door to
    leave room for this framing within `CAP`."""
    import session_routes
    try:
        text = session_routes.read_now("/seat/brief", token or "", SEAT_TIMEOUT).get("text")
    except (Exception, SystemExit):  # noqa: BLE001
        return None
    if not isinstance(text, str) or not text.strip():
        return None
    if not rulings:
        return text.rstrip()
    return (f"{text.rstrip()}\n\nThe committed decisions and the rooms' instructions the seat acts under are not in "
            f"the brief: read them with `{hooks.PYTHON_FORM} {HERE / 'seat_section.py'}`.")


def _rulings(session: str, token: str | None) -> tuple[str, str]:
    """(the seat's standing rulings, the line that says how to read them) for a session that holds
    the seat, as `seat_section.py` prints them, or why they could not be read. A harness with no
    prompt of its own for them, as Claude's module has, loses them in a compaction with the rest."""
    import seat_section
    import session_routes
    command = f"`{hooks.PYTHON_FORM} {HERE / 'seat_section.py'}`"
    pointer = f"You hold the seat: read its standing rulings with {command}."
    try:
        try:
            items = session_routes.read_now("/knowledge/units", token, SEAT_TIMEOUT).get("items")
        except session_routes.Refused as refused:
            if not seat_section.knows_nothing(refused):
                raise
            items = []  # a workspace with no lanes holds no knowledge: no rulings, not unread ones
        if not isinstance(items, list):
            raise ValueError("the knowledge units answered no list")
    except (Exception, SystemExit) as e:  # noqa: BLE001
        line = f"You hold the seat; its standing rulings could not be read ({e}): read them with {command}."
        return line, line
    try:
        accounts = session_routes.read_now("/accounts", token, SEAT_TIMEOUT).get("items")
        from datetime import datetime, timezone
        burns = seat_section.live_burns(accounts, datetime.now(timezone.utc)) if isinstance(accounts, list) else None
    except (Exception, SystemExit):  # noqa: BLE001 — the section says the burns went unread
        burns = None
    return seat_section.compose(items, burns), pointer


def _handed(ws: Path, session: str, records: dict[str, dict]) -> str:
    """The session's latest checkpoint at its epoch, as the door holds it: its text, or why there is
    none. The daemon, not this file, knows whether a directive acknowledged since made it stale."""
    try:
        import session_routes
        token = (records.get(session) or {}).get("token")
        if not token:
            raise LookupError("no stored token")
        got = session_routes.checkpoint_now(session, token, FETCH_TIMEOUT)
    except (Exception, SystemExit) as e:  # noqa: BLE001 — whatever stops the read, the pointer stands in
        last = _last(ws, session)
        if last is None:
            return f"This session has no checkpoint recorded here, and the platform could not be asked ({e}). {REBUILD}"
        return (f"Your last checkpoint ({last.get('boundary')}, {last.get('at')}) is at {_where(last, session)}; "
                f"its text could not be fetched ({e}). Read it, and any directive you acknowledged after it, then act.")
    if got is None:
        return f"This session has no checkpoint recorded at this epoch. {REBUILD}"
    said = f"Your last checkpoint, {got.get('boundary')} at {got.get('at')}"
    if got.get("text") is not None:
        return f"{said}, follows. Act on it and on any directive you acknowledged after it.\n\n{got['text']}"
    if got.get("expired"):
        return f"{said}, expired on {got.get('expires_at')}. {REBUILD}"
    return f"{said}, is at {got.get('note')}. Read it, and any directive you acknowledged after it, then act."


def keep(session: str, cwd: Path) -> str:
    """What a compaction's summary must keep verbatim: the session, its branch and its last
    checkpoint. The card, its pull request and the lease are the daemon's, and the rebrief after
    the compaction restates them."""
    try:
        r = subprocess.run(["git", "symbolic-ref", "--short", "HEAD"], cwd=cwd,
                           # bound: the hook's budget; a miss prints the branch as unknown
                           capture_output=True, text=True, timeout=2)
        branch = r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        branch = ""
    try:
        from local_workspace import workspace_root
        # bound: the hook's budget; a miss prints the last checkpoint as none recorded
        ws = workspace_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or cwd), timeout=2.0)
        last = _last(ws, session) if ws else None
    except Exception:  # noqa: BLE001 — what cannot be read is said to be unknown
        last = None
    return (f"Keep verbatim: steering session {session}; branch {branch or 'unknown'}; "
            f"last checkpoint {(last.get('checkpoint') or last['note']) if last else 'none recorded'}.")


def main() -> int:
    result = _help_or_error()
    if result is not None:
        return result
    if sys.argv[1:2] == ["--keep"]:
        print(keep(sys.argv[2], Path.cwd()))
        return 0
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        from bind import records
        from local_workspace import workspace_root
        ws = workspace_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or os.getcwd()),
                            # bound: the hook's budget; a miss drops the rebrief, and a hook never fails the start it is attached to
                            timeout=2.0)
        text = context(payload, ws, records(ws)) if ws else None
    except Exception:  # noqa: BLE001 — a hook never fails the start it is attached to
        return 0
    if text and payload.get("hook_event_name") == "SessionStart":
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
