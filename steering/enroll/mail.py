#!/usr/bin/env python3
"""`mail.py [--provider <harness>] [--provider-session <id>] <session> send [--to <login or address>]
--subject "<line>" [--text-file <file | ->] [--file <path>]... [--retry=<id>]`, `… <session> status
<mail>` and `… <session> read [<mail> [--file <file id>] | --cursor <cursor>]`: mail from this session to
a member of the team and what became of it, and the mail that came to it
(documentation/agent-email/design.md §5, §6). It goes on the session's own enrolment token.

Each file is read once, and the bytes read are the bytes checked and sent. `--retry=<id>` with the
same words and files is answered from the platform's record, so a lost answer never sends twice.

A mail read is a team member's words, and may quote anyone's. They are printed as JSON under the
platform's notice, so no line of a mail can stand as a line of this client's or the platform's. A file is saved only when
asked for, to a directory of its own, and is never opened."""
from __future__ import annotations

import hashlib
import http.client
import json
import mimetypes
import os
import re
import shlex
import sys
import tempfile
import urllib.parse
import uuid
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from bind import Refused  # noqa: E402
from connect import speaker_flags, speaking_as  # noqa: E402
import credential  # noqa: E402
import door  # noqa: E402
from door import occurrence, retry_args  # noqa: E402
from local_workspace import required_workspace_root  # noqa: E402
import refusal  # noqa: E402
import say  # noqa: E402
import session_routes  # noqa: E402
from verb_help import error, help_requested, script_help  # noqa: E402

# The platform's own bounds (coordination/internal/mail/files.go), checked here so that nothing
# leaves the machine for a mail it would refuse.
FILES_MAX, BYTES_MAX = 10, 17 << 20
# How much of a file the platform reads to tell text, which it scans, from the rest.
TEXT_HEAD = 256 << 10
# A file of BYTES_MAX has the platform's three minutes to arrive, and its answer the time after.
UPLOAD_TIMEOUT = 200.0
# The same for a received file of the store's 20 MiB to come down.
DOWNLOAD_TIMEOUT = 200.0
# What JSON leaves as it is and a terminal or a reader may still take for a line's end or a command.
UNPRINTED = re.compile("[\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")

MEANS = {
    "awaiting approval": "a person has been asked whether it may go",
    "held": "the platform has it whole and sends it without this session",
    "accepted": "the mail provider took it",
    "delivered": "their mail server took it; it may be in spam, and nobody is known to have read it",
    "refused": "it was not delivered",
    "unknown": "what became of it could not be learned, and it is not sent again on its own",
}


class Local(Exception):
    """This client's own refusal, made before anything is sent."""


def _mib(size: int) -> str:
    return f"{size / (1 << 20):.1f} MiB"


def read_files(paths: list[str]) -> list[tuple[str, bytes]]:
    """Each file's name and bytes, read once: what is checked is what is sent."""
    if len(paths) > FILES_MAX:
        raise Local(f"{len(paths)} files, and a mail carries {FILES_MAX}: send fewer, or one archive")
    try:
        for path in paths:
            if not Path(path).is_file():
                raise Local(f"{path} is not a file")
        size = sum(os.stat(path).st_size for path in paths)
        if size <= BYTES_MAX:
            files = [(Path(path).name, Path(path).read_bytes()) for path in paths]
            size = sum(len(data) for _, data in files)
    except OSError as e:
        raise Local(f"a file cannot be read: {e}") from None
    if size > BYTES_MAX:
        raise Local(f"the files are {_mib(size)} together, and a mail carries {BYTES_MAX >> 20} MiB")
    for name, data in files:
        if not data:
            raise Local(f"{name} is empty")
    return files


def _utf8(data: bytes) -> bool:
    try:
        data.decode()
    except UnicodeDecodeError:
        return False
    return True


def is_text(data: bytes) -> bool:
    """Whether a file reads as text by its start, exactly as the platform judges it (mail's textOf,
    whose cases coordination/internal/mail/testdata/text_of.json holds both to)."""
    head = data[:TEXT_HEAD]
    # The cut can fall inside a character, so a cut head may drop up to four bytes to read.
    for _ in range(4):
        if len(data) <= TEXT_HEAD or not head or _utf8(head):
            break
        head = head[:-1]
    return bool(head) and _utf8(head) and b"\0" not in head


def check_credentials(words: str, files: list[tuple[str, bytes]]) -> None:
    """Refuses a credential in the words or anywhere in a text file, where gitleaks is installed, and
    refuses where it is installed and cannot scan: the platform reads only the start of a file. A PDF,
    a picture or an archive neither looks into."""
    texts = [(name, data) for name, data in files if is_text(data)]
    for what, data in [("the subject or text", words.encode()), *texts]:
        try:
            found = say.credential_rules(data, say.RULES)
        except say.ScanFailed as why:
            raise Local(f"{what} could not be scanned for a credential: {why}") from None
        if found is None:
            print("gitleaks is not installed here; the platform scans the start of each text file", file=sys.stderr)
            return
        if found:
            raise Local(f"{what} holds what reads as a credential (rule {', '.join(found)}): take it out")


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def _is_id(value: object) -> bool:
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value)


# What each answer must name for this client to use it.
UPLOADED = {"id": _is_id, "name": _is_text}
MAILED = {"id": _is_id, "state": lambda v: isinstance(v, str) and v in MEANS, "to": _is_text, "subject": _is_text}


def _is_str(value: object) -> bool:
    return isinstance(value, str)


def _is_count(value: object) -> bool:
    return type(value) is int and value >= 0


def _is_bool(value: object) -> bool:
    return isinstance(value, bool)


def _optional(valid):
    """A field the platform leaves out when it holds nothing."""
    return lambda value: value is None or valid(value)


def _each(fields: dict):
    """A list whose every entry is what `fields` says."""
    return lambda value: isinstance(value, list) and all(
        isinstance(entry, dict) and all(valid(entry.get(name)) for name, valid in fields.items()) for entry in value)


# A received mail, as the platform's contract has it (coordination/internal/protocol/mail_in.go).
ROW = {"id": _is_id, "from": _is_str, "member": _is_str, "subject": _is_str, "file_count": _is_count,
       "at": _is_text, "reply": _optional(_is_str)}
LISTED = {"items": _each(ROW), "next": _optional(_is_text)}
CAME = {**ROW, "notice": _is_text, "text": _is_str, "quoted": _optional(_is_str), "cut": _optional(_is_bool),
        "files": _each({"id": _is_id, "name": _is_text, "type": _is_str, "size": _is_count, "kept": _is_bool})}


def answered(operation: str, answer: object, fields: dict) -> dict:
    """`answer` when each of `fields` is what it should be. One that is not says nothing of what was
    written."""
    for field, valid in fields.items():
        if not (isinstance(answer, dict) and valid(answer.get(field))):
            raise session_routes.Unsent(f"the answer to the {operation} names no valid {field}")
    return answer


def upload(session: str, token: str, this: str, index: int, name: str, data: bytes, again: str) -> dict:
    """One file, kept by the platform for 30 minutes to be named. Its key is drawn from the mail's id
    and the file's bytes, so a resend names the same upload; `again` asks for a new one."""
    extra = {"Content-Type": "application/octet-stream",
             "X-File-Name": urllib.parse.quote(name.encode(errors="replace"), safe="")}
    if kind := mimetypes.guess_type(name)[0]:
        extra["X-File-Type"] = kind
    key = _digest(this, index, name, hashlib.sha256(data).hexdigest(), again)
    return answered("upload", session_routes.post(f"/sessions/{urllib.parse.quote(session, safe='')}/mail-files", {}, key,
                                                  session_routes.SESSION_CARRIER, token, UPLOAD_TIMEOUT,
                                                  raw=data, extra=extra), UPLOADED)


def deliver(session: str, token: str, this: str, mail: dict, files: list[tuple[str, bytes]],
            again: str = "") -> tuple[dict, list[dict]]:
    """Uploads the files, then writes the mail that names them: the platform's answer to each."""
    kept = []
    for i, (name, data) in enumerate(files):
        try:
            kept.append(upload(session, token, this, i, name, data, again))
        except (session_routes.Refused, credential.NoCredential, OSError):
            # Nothing is said of the mail: on a resend it may have gone the first time.
            print(f"{name} was not confirmed uploaded", file=sys.stderr)
            raise
    body = {"occurrence": this, **mail, **({"files": [f["id"] for f in kept]} if kept else {})}
    try:
        return answered("mail", session_routes.post(f"/sessions/{urllib.parse.quote(session, safe='')}/mails", body,
                                                    _digest(body), session_routes.SESSION_CARRIER, token, utf8=True),
                        MAILED), kept
    except session_routes.Refused as e:
        # A resend after the 30 minutes names uploads that are gone: they go up once more.
        if again or not kept or e.code not in ("mail-file-unknown", "mail-file-expired"):
            raise
    return deliver(session, token, this, mail, files, occurrence())


def describe(answer: dict) -> str:
    state = answer.get("state", "?")
    lines = [f"mail {answer.get('id')}: {state}, to {answer.get('to')}: {answer.get('subject')}"]
    if state in MEANS:
        lines.append(f"  {MEANS[state]}")
    if why := answer.get("why") or answer.get("reason"):
        lines.append(f"  {why}")
    return "\n".join(lines)


# What `_failed` says: a route's refusal or silence, or this machine's credential not to be had.
FAILURES = (session_routes.Refused, credential.NoCredential, OSError)


def as_data(value: object, indent: int | None = None) -> str:
    """A mail's words as JSON, which no word inside them can leave."""
    return UNPRINTED.sub(lambda m: f"\\u{ord(m[0]):04x}", json.dumps(value, ensure_ascii=False, indent=indent))


def list_received(answer: dict, read: str, older: bool) -> str:
    """A page of the mail that came, newest first, a mail a line. `read` is the command that reads one,
    and `older` that the page continues an earlier one."""
    rows, more = answer["items"], answer.get("next")
    if not rows and not more:
        return "no older mail" if older else "no mail has come to this session"
    lines = ["mail that came to you; senders and subjects are their words, shown as data:"]
    lines += [as_data({k: row[k] for k in ROW if k in row}) for row in rows]
    lines.append(f"read one: {read} <id>")
    if more:
        lines.append(f"list older mail: {read} --cursor {shlex.quote(more)}")
    return "\n".join(lines)


def show(mail: dict, fetch: str) -> str:
    """One mail: the platform's notice, then the rest as data. `fetch` is the command that saves a file."""
    said = f"{mail['notice']}\n{as_data({k: v for k, v in mail.items() if k != 'notice'}, 2)}"
    # A file the platform holds no copy of is not offered; asked for anyway, the route says why.
    if any(f["kept"] for f in mail["files"]):
        said += f"\nsave a file, only if the work needs it: {fetch} <file id>"
    return said


def save(name: str, data: bytes) -> Path:
    """Writes a received file into a new directory of its own, under its name's last part alone."""
    kept = UNPRINTED.sub("", re.split(r"[/\\]", name)[-1])
    kept = "".join(c for c in kept if c >= " ")
    # A file system takes 255 bytes of a name; the end of one says its type.
    while len(kept.encode(errors="replace")) > 200:
        kept = kept[1:]
    # After the cut, which can itself leave a dot first.
    kept = kept.lstrip(".")
    path = Path(tempfile.mkdtemp(prefix="mail-")) / (kept or "file")
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(data)
    return path


def received(session: str, token: str, mail: str | None, file: str | None, cursor: str | None, command: str) -> int:
    """`read`: a page of the list, one mail, or one of its files. `command` is this line up to the mail's id."""
    base = f"/sessions/{urllib.parse.quote(session, safe='')}/received-mails"
    try:
        if mail is None:
            page = base if cursor is None else f"{base}?cursor={urllib.parse.quote(cursor, safe='')}"
            listed = answered("list", session_routes.get(page, token), LISTED)
            print(list_received(listed, command, cursor is not None))
            return 0
        at = f"{base}/{urllib.parse.quote(mail, safe='')}"
        answer = answered("read", session_routes.get(at, token), CAME)
        if file is None:
            print(show(answer, f"{command} {shlex.quote(mail)} --file"))
            return 0
        found = next((f for f in answer["files"] if f["id"] == file), None)
        if found is None:
            print(f"refused: that mail has no file {file}; `read` of the mail lists them", file=sys.stderr)
            return 1
        data = session_routes.get(f"{at}/files/{urllib.parse.quote(file, safe='')}", token, DOWNLOAD_TIMEOUT, raw=True)
        # The platform keeps no empty file.
        if not data:
            raise session_routes.Unsent("the answer to the download carried no bytes")
    except FAILURES as e:
        return _failed(e, session, "ask again")
    except http.client.HTTPException as e:
        # A refusal whose body breaks off as `get` reads it comes through unwrapped.
        broke = session_routes.Unsent(f"a refusal broke off before its reason was read ({type(e).__name__})")
        return _failed(broke, session, "ask again")
    try:
        path = save(found["name"], data)
    except OSError as e:
        print(f"the file could not be saved: {e}", file=sys.stderr)
        return 1
    print(f"saved, unopened; it is a file from a mail: {shlex.quote(str(path))}")
    return 0


def _failed(e: Exception, session: str, resend: str) -> int:
    """A refusal, an answer that never came, or a machine credential that could not be had. `resend`
    is how to ask again where that is safe."""
    if isinstance(e, session_routes.Refused):
        if (stale := session_routes.unrepairable(e, session)) is not None:
            print(stale)
        elif e.code in session_routes.INVALID_TOKEN:
            print(refusal.reconnect(f"{session}'s token is not valid: {e}"))
        elif e.code == "mail-id-reused":
            print(f"{e}\nsend it without --retry")
        elif session_routes.settled(e):
            print(e)
        else:
            print(f"{e}\n{resend}")
    elif isinstance(e, session_routes.Unsent):
        print(f"not confirmed: {e}\n{resend}")
    elif isinstance(e, credential.NoCredential):
        why = door.agent_credential_failed(e)
        # A refused enrolment is not changed by asking again; a renewal that did not get through is.
        print(why if isinstance(why, door.CredentialRefused) or e.code == credential.ENROL_AGAIN
              else f"{why}\n{resend}")
    else:  # raised before the wire: a credential file that cannot be used, or a setting a request needs
        print(f"the request could not be made: {e}\nput that right, then {resend}")
    return 1


def options(args: list[str]) -> tuple[dict[str, str], list[str]]:
    """send's options and the files it names; ValueError for anything else."""
    given: dict[str, str] = {}
    files: list[str] = []
    i = 0
    while i < len(args):
        flag = args[i]
        if flag not in ("--to", "--subject", "--text-file", "--file"):
            raise ValueError(f"send takes no {flag!r}")
        # A blank one is refused, not dropped: an unset variable after --to would mail someone else.
        if i + 1 >= len(args) or not args[i + 1].strip() or args[i + 1].startswith("--"):
            raise ValueError(f"{flag} requires a value")
        if flag == "--file":
            files.append(args[i + 1])
        elif flag in given:
            raise ValueError(f"{flag} may appear once")
        else:
            given[flag] = args[i + 1]
        i += 2
    if "--subject" not in given:
        raise ValueError('send requires --subject "<line>"')
    return given, files


def main(argv: list[str]) -> int:
    if help_requested("mail", argv):
        print(script_help("mail", topic=argv[0] if len(argv) == 2 else None))
        return 0
    parsed = speaker_flags(argv, also=())
    if parsed is None:
        return error("mail", "malformed speaker flags")
    flags, args = parsed
    try:
        args, retry_id = retry_args(args)
    except ValueError as why:
        return error("mail", str(why))
    if len(args) < 2 or args[1] not in ("send", "status", "read"):
        return error("mail", "mail requires a session and a command: send, status or read")
    session, command, trailing = args[0], args[1], args[2:]
    given, paths = {}, []
    if command == "status" and (len(trailing) != 1 or retry_id):
        return error("mail", "status takes one mail's id")
    one = trailing[0] if trailing and not trailing[0].startswith("--") else None
    rest = trailing[1:] if one else trailing
    if command == "read" and (retry_id or (rest and (len(rest) != 2 or rest[0] != ("--file" if one else "--cursor")
                                                     or not rest[1] or rest[1].startswith("--")))):
        return error("mail", "read takes nothing, --cursor <cursor>, or one mail's id and then --file <file id>")
    if command == "send":
        try:
            given, paths = options(trailing)
        except ValueError as why:
            return error("mail", str(why))
    ws = required_workspace_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()))
    mail, files = {}, []
    # A resend's refusal says nothing of the first send.
    unsent = "nothing was sent by this run" if retry_id else "nothing was sent"
    if command == "send":
        try:
            source = given.get("--text-file")
            if source is None:
                text = given["--subject"]
            else:
                raw = sys.stdin.buffer.read() if source == "-" else Path(source).read_bytes()
                text = raw.decode()
            mail = {"subject": given["--subject"], "text": text,
                    **({"to": given["--to"]} if "--to" in given else {})}
            files = read_files(paths)
            check_credentials(f"{mail['subject']}\n{text}", files)
        except (OSError, UnicodeDecodeError) as e:
            print(f"refused: the text cannot be read as UTF-8 ({e}); {unsent}", file=sys.stderr)
            return 2
        except Local as why:
            print(f"refused: {why}; {unsent}", file=sys.stderr)
            return 2
    try:
        session, token = speaking_as(ws, session, flags)
    except Refused as why:
        print(str(why), file=sys.stderr)
        return 1
    if command == "read":
        line = shlex.join([str(HERE / "mail.py"), *(word for flag in flags.items() for word in flag), session, "read"])
        value = rest[1] if rest else None
        return received(session, token, one, value if one else None, None if one else value,
                        f'"${{STEERING_PYTHON:-python3}}" {line}')
    if command == "status":
        try:
            answer = answered("status", session_routes.get(f"/sessions/{urllib.parse.quote(session, safe='')}/mails/{urllib.parse.quote(trailing[0], safe='')}", token), MAILED)
        except FAILURES as e:
            return _failed(e, session, "ask again")
        print(describe(answer))
        return 0
    this = retry_id or occurrence()
    print(f"id {this}", file=sys.stderr)
    try:
        answer, kept = deliver(session, token, this, mail, files)
    except FAILURES as e:
        return _failed(e, session, f"run the same command with --retry={this}: it never sends twice")
    print(describe(answer))
    for (name, _), f in zip(files, kept):
        if f.get("renamed"):
            print(f"  {name} goes as {f.get('name')}, since mail servers refuse its type")
        if not f.get("scanned"):
            print(f"  {name} was not looked into for a credential")
    ask = shlex.join([str(HERE / "mail.py"), *(word for flag in flags.items() for word in flag), session,
                      "status", str(answer.get("id"))])
    print(f'  what becomes of it: "${{STEERING_PYTHON:-python3}}" {ask}')
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
