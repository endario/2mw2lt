#!/usr/bin/env python3
"""`ack.py <session> <directive id>`: record receipt of a relayed directive."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
import shutil
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import atomic_file  # noqa: E402
from local_workspace import required_workspace_root  # noqa: E402


def valid_token(value: object) -> bool:
    """One run of non-whitespace. Anything else cannot make a verb line: the door's grammar reads
    the token as the last field, so a blank or spaced one silently becomes a plain message."""
    return isinstance(value, str) and bool(value) and not any(c.isspace() for c in value)


def token_path(ws: Path, session: str) -> Path:
    return ws / ".claude" / "steering-tokens" / hashlib.sha256(session.encode()).hexdigest()[:32]


def record_dir(ws: Path, session: str) -> Path:
    """The directory of one enrolment's alone holding a whole copy of its record, which a Linux cage
    binds in place of the record so that a rewrite is read inside it (#13210); `store.Copied` in Go."""
    p = token_path(ws, session)
    return p.with_name(p.name + ".d")


@contextmanager
def _locked(ws: Path):
    """The token store's lock, which every current writer of a record and its copy takes, in Go too."""
    d = ws / ".claude" / "steering-tokens"; d.mkdir(parents=True, exist_ok=True)
    fd = os.open(d / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _copy(ws: Path, session: str, rec: dict, raw: str) -> None:
    """Keep raw, rec's record, as its copy. A copy naming another provider session, or none, is another
    enrolment's under the name: its directory goes, so a cage still binding it never reads this one."""
    d = record_dir(ws, session)
    try:
        was = json.loads((d / "record").read_text())
    except (OSError, ValueError):
        was = None
    if not (isinstance(was, dict) and was.get("session") == session and was.get("provider_session")
            and was.get("provider_session") == rec.get("provider_session")):
        try:
            shutil.rmtree(d)
        except FileNotFoundError:
            pass
        d.mkdir(mode=0o700)
    atomic_file.write_atomic(d / "record", raw, 0o600)


def remove(ws: Path, session: str, token: str | None = None) -> bool:
    """Forget the session's record and its copy; given `token`, only while the record still holds it,
    so an enrolment stored since stays. False where it stays. A part already gone is no failure;
    anything else raises, as unlink does."""
    p = token_path(ws, session)
    with _locked(ws):
        if token is not None:
            try:
                held = json.loads(p.read_text())
            except FileNotFoundError:
                held = None
            except ValueError:
                return False
            if isinstance(held, dict) and held.get("token") != token:
                return False
        p.unlink(missing_ok=True)
        try:
            shutil.rmtree(record_dir(ws, session))
        except FileNotFoundError:
            pass
    return True


def store(ws: Path, session: str, token: str, provider_session: str | None = None,
          provider: str | None = None, authority: str | None = None, epoch: int | None = None) -> Path:
    """`provider_session` is what the enrollment was minted for; a reader that has one of its own
    can then tell a name it derived from a name that merely collided with it. `provider` is the
    harness it was minted as, which a Stop gate reads to know whether this harness's turn can be
    refused at all (doc 203 D6). `authority` and `epoch` mark a credential Go issued
    (`session_routes`)."""
    p = token_path(ws, session); p.parent.mkdir(parents=True, exist_ok=True)
    rec = {"session": session, "token": token}
    if provider:
        rec["provider"] = provider
    if provider_session:
        rec["provider_session"] = provider_session
        # A replacement credential still belongs to the launch's linked thread. Reassigning
        # the name to another provider session must not inherit that link.
        try:
            previous = json.loads(p.read_text())
        except (OSError, ValueError):
            previous = None
        if (isinstance(previous, dict) and previous.get("session") == session
                and previous.get("provider_session") == provider_session
                and valid_token(previous.get("thread"))):
            rec["thread"] = previous["thread"]
    if authority:
        rec["authority"], rec["epoch"] = authority, epoch
    raw = json.dumps(rec)
    with _locked(ws):
        # Replaced whole, so a reader finds the old record or the new one and never a part.
        atomic_file.write_atomic(p, raw, 0o600)
        _copy(ws, session, rec, raw)
    return p


def _written(p: Path) -> tuple[float, str]:
    try:
        return p.stat().st_mtime, p.name
    except OSError:
        return 0.0, p.name


def records(ws: Path) -> dict[str, dict]:
    """The workspace's stored `enroll:` records by session name, the newest written first. A file
    whose name is not the hash of the session it claims is ignored: the name is the only thing
    tying the two."""
    out: dict[str, dict] = {}
    d = ws / ".claude" / "steering-tokens"
    for p in sorted(d.glob("*"), key=_written, reverse=True) if d.is_dir() else []:
        try:
            rec = json.loads(p.read_text())
            session, token = rec["session"], rec["token"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if isinstance(session, str) and valid_token(token) and token_path(ws, session) == p:
            out[session] = rec
    return out


def provider_ids(known: dict[str, dict], psession: str | None) -> tuple[str | None, str | None]:
    """The enrolled identity and the identity the harness serves, linked by a launch's record.

    Most sessions use one id for both. A worker's job is enrolled before its thread is linked;
    either id resolves that same pair. Conflicting links cannot pick an identity by file order.
    """
    mine = {name: rec for name, rec in known.items()
            if psession and valid_token(rec.get("provider_session"))
            and psession in (rec["provider_session"], rec.get("thread"))}
    enrolled = {rec["provider_session"] for rec in mine.values()}
    served = {rec["thread"] for rec in mine.values() if valid_token(rec.get("thread"))}
    if len(enrolled) > 1 or len(served) > 1:
        raise ValueError(f"conflicting enrollment links for {psession} in {', '.join(sorted(mine))}: "
                         "repair these stored records before reconnecting")
    canonical = next(iter(enrolled), psession)
    return canonical, next(iter(served), canonical)


def minted_for(ws: Path, provider_session: object) -> str | None:
    """The token of the enrollment stored here for this harness session, picked as
    `connect.own_enrolment` picks it when no name is given: the record minted for it, else a lone
    record that names no session. None otherwise; the door checks whatever is sent."""
    known = records(ws)
    mine = [rec for rec in known.values()
            if provider_session and rec.get("provider_session") == provider_session]
    if not mine and len(known) == 1 and not next(iter(known.values())).get("provider_session"):
        mine = list(known.values())
    return mine[0]["token"] if mine else None


from secret_input import read_secret  # noqa: E402
from verb_help import error, help_requested, script_help  # noqa: E402


def main(argv: list[str]) -> int:
    if help_requested("ack", argv):
        print(script_help("ack", topic=argv[0] if len(argv) == 2 else None))
        return 0
    if argv[:1] == ["--store"]:
        if not (len(argv) == 2 or (len(argv) == 4 and argv[2] == "--provider-session")):
            return error("ack", "--store requires a session, with optional --provider-session <id>, "
                         "and the token on stdin")
        if not valid_token(argv[1]) or argv[1].startswith("-"):
            return error("ack", "--store requires a session name")
        if len(argv) == 4 and (not valid_token(argv[3]) or argv[3].startswith("-")):
            return error("ack", "--provider-session requires an id")
        token = read_secret("token: ")
        if not valid_token(token):
            return error("ack", "--store requires a non-whitespace token on stdin, read from the enrol reply")
        ws = required_workspace_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()))
        print(f"stored: {store(ws, argv[1], token, argv[3] if len(argv) == 4 else None)}"); return 0
    if len(argv) != 2:
        return error("ack", "ack requires a session and directive id")
    if any(arg.startswith("-") for arg in argv):
        return error("ack", "unknown ack option")
    if not valid_token(argv[0]):
        return error("ack", "ack requires a session name")
    if not go_directive(argv[1]):
        return error("ack", "ack requires a valid directive id")
    ws = required_workspace_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()))
    session, ulid = argv
    try:
        reply = acknowledge(ws, session, ulid)
    except LookupError as e:
        print(e, file=sys.stderr); return 1
    if reply.startswith("already acknowledged:"):
        print(reply); return 0
    from door import display_reply  # noqa: E402
    print("acked" if reply.startswith("acked:") else f"not acked: {display_reply(reply, 200)}")
    return 0 if reply.startswith("acked:") else 1


def valid_directive(ws: Path, directive: str) -> bool:
    """A directive's id as Go mints it: a UUID."""
    return go_directive(directive)


def go_directive(directive: str) -> bool:
    try:
        return str(uuid.UUID(directive)) == directive
    except ValueError:
        return False


def acknowledge(ws: Path, session: str, ulid: str) -> str:
    """Acknowledge a directive on the session's stored token, on Go's acknowledgement route.
    Raises LookupError when no usable token is stored."""
    try:
        token = json.loads(token_path(ws, session).read_text())["token"]
    except (OSError, ValueError, KeyError):
        raise LookupError(f"no stored token for {session}: enroll first") from None
    if not valid_token(token):
        raise LookupError(f"the stored token for {session} is not one: enroll again")
    import session_routes  # noqa: E402
    return session_routes.acknowledge(session, token, ulid)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
