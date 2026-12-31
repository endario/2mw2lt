#!/usr/bin/env python3
"""`hold.py [--until-event|--service|--wake plugin|plugin-frames] [--provider <harness>] [--provider-session <id>] [--pid <pid>] [<session>]`:
hold this session's stream at its agent.

`--until-event` exits 0 once it has printed the first frame the session must act on, so a
harness that wakes an idle session when a background command ends is woken by that frame — no
watch deadline to re-arm (#231).

`--wake plugin` is the plugin's hooks module holding the stream for the life of the process
(#3872 D3). It holds through every frame and prints, for each, only its id, its kind and
whether it wakes the session: the frame's text stays in the recording, which the module hands the
model through a tool, so it never reaches a row the person could have typed. It runs only while
the module's holder claim is fresh.

`--wake plugin-frames` is the same hold for a harness whose plugin cannot start a turn — the
frames server, which serves the stream to a tool the session must call. The stream declares
that lesser capability, so the agent types a wake into the session as the frames pointer
instead of refusing it as one the plugin answers itself (#7229).

Every value the hold needs is read, not carried: the token from the enrollment's own store,
the runtime id derived from the running process the way `bind:` pinned it, the session name
from the enrollment minted for it, and the port from the workspace's record of its agent. A
shell that opens the stream therefore needs nothing exported from the one that ran `connect`
— a value printed for one shell and re-typed into another was how a stream opened with a
runtime id the epoch had superseded, refused exactly as a genuinely stale one is (#1073).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
import contextlib
import fcntl
import hashlib
import json
import os
import re
import time
import uuid
import urllib.request
import urllib.error
from datetime import datetime, timezone
from typing import Callable

sleep = time.sleep

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import holder  # noqa: E402
from local_workspace import agent_key_file, agent_port, path_header, required_workspace_root, workspace_header  # noqa: E402
from moments import moment  # noqa: E402
import door  # noqa: E402
from bind import Refused, bind, incarnation, pid_arg  # noqa: E402
from connect import agent_says, hand_over_pane, hand_over_tab, harness_of, minted_name, own_enrolment, project_dir, records  # noqa: E402
import machine_harness as harness_mod  # noqa: E402
from process_probe import Undetermined  # noqa: E402
import spool  # noqa: E402
from verb_help import current_args, error, help_requested, script_help  # noqa: E402

REOPEN_AFTER = 2.0    # seconds between opens; the loop the skills carried slept the same
HOLD_READ = 90.0      # the agent keeps the stream alive every 20s; several missed means dead
MAX_FRAME_RECORD_BYTES = 64 * 1024
# The frames `--until-event` ends on. Presence, usage and fleet are state a later frame restates,
# and `closed` for an uplink is reopened here; a revoked hold is the session's to answer.
# Inform says are buffered by --until-event until another frame wakes it.
# A room frame says a room has a message the brain has not read (doc 156 §7).
ACTS = frozenset({"envelope", "say", "seat", "kick", "room"})
# Except a usage frame moving this session's account to this verdict: the pack-up trigger
# (doc 117 §5).
PACK_UP = "excluded"
# The refusals a plugin's hold outlives by holding again: the process is not observed yet (its
# presence is spooled for the agent to relay), or coordination could not answer just then. Any
# other refusal of the stream or of a rebind is the enrolment's or the incarnation's, which
# holding again cannot change, so the plugin stops and says why (#5641).
CURABLE = frozenset({"incarnation-unobserved", "parent-unavailable", "standing-epoch-unsettled", "uplink-stale"})
# The refusals of a plugin's hold that its process cures by binding itself to its own enrolment, once:
# a runtime the enrolment is not bound to, as after a resume or restart (#5641), and a session moved
# to this machine while still bound to the process the machine it left observed (#11327). A bind
# refused because this process is not observed yet spools its presence and holds again.
REBINDS = frozenset({"hold-runtime-not-current", "hold-incarnation-unobserved"})
REFUSAL_CODE = re.compile(r"refused \(\d+\): ([a-z][a-z-]*)")
STOPPED_REMEDY = "run /2mw2lt:connect, which the plugin's hold follows"


def _frame(line: str) -> dict | None:
    if not line.startswith("data: "):
        return None
    try:
        frame = json.loads(line[6:])
    except ValueError:
        return None
    return frame if isinstance(frame, dict) else None


def is_inform(line: str) -> bool:
    frame = _frame(line)
    return bool(frame) and frame.get("kind") == "say" and frame.get("class") == "inform"


def is_usage(line: str) -> bool:
    frame = _frame(line)
    return bool(frame) and frame.get("kind") == "usage"


# How far two namings of one window's reset may sit apart and still be one exclusion: the
# reset is re-derived at every reading and its sub-second part moves with it — one exhausted
# account's frames named 22:59:59.611396, 23:00:00.490070 and everything between, all one
# reset (2026-09-30, #3222). Taken as a string, each reading was a new exclusion and woke a
# session that had already been told — five times in an hour. The windows the daemon reads are
# hours to days wide, so seconds of tolerance cannot merge two of them.
RESET_JITTER = 2.0


def exclusion_of(verdict: dict) -> datetime | str:
    """The moment `verdict`'s exclusion lifts, or the string it named when that cannot be
    computed (`""` when it names none). Compared through `same_exclusion`."""
    until = verdict.get("until")
    named = moment(until)
    return named if named is not None else until if isinstance(until, str) else ""


def same_exclusion(found: datetime | str, seen: datetime | str | None) -> bool:
    """That `found` names the exclusion `seen` was woken for: the same moment within
    `RESET_JITTER`, or — when either naming cannot be a moment — the same string."""
    if isinstance(found, datetime) and isinstance(seen, datetime):
        return abs((found - seen).total_seconds()) < RESET_JITTER
    return found == seen


def verdict_of(line: str) -> str | None:
    """The verdict state a usage frame carries, or None for any other line — and for an
    exclusion that has already lifted, a stale reading that would otherwise wake the session on
    nothing (#1459)."""
    if not is_usage(line):
        return None
    verdict = _frame(line).get("verdict")
    if not isinstance(verdict, dict):
        return None
    until = exclusion_of(verdict)
    return None if isinstance(until, datetime) and until <= datetime.now(timezone.utc) \
        else verdict.get("state")


def exclusion(line: str) -> datetime | str | None:
    """Which exclusion a usage frame carries (`""` when it names none), or None when the frame
    excludes nothing or its exclusion has already lifted — `exclusion_of` names it."""
    if verdict_of(line) != PACK_UP:
        return None
    return exclusion_of(_frame(line)["verdict"])


def lifted(line: str) -> bool:
    """Whether a usage frame is an exclusion that has already lifted, which clears the one
    remembered (#1459). Being ranked again does not: that is the forecast crossing back."""
    frame = _frame(line)
    verdict = frame.get("verdict") if frame and frame.get("kind") == "usage" else None
    return (isinstance(verdict, dict) and verdict.get("state") == PACK_UP
            and verdict_of(line) is None)


def seat_of(line: str) -> int | None:
    """The generation a seat frame names, or None for any other line."""
    frame = _frame(line)
    if not frame or frame.get("kind") != "seat":
        return None
    generation = frame.get("generation")
    return generation if type(generation) is int else None


def acts(line: str, seen: datetime | str | None = None, seated: int | None = None) -> bool:
    """Whether a stream line is a frame the session must act on. `seen` is the exclusion the
    session was last woken for, by the moment it lifts. An account whose forecast crosses the
    threshold back and forth is excluded again with the same reset, and that wakes nothing
    more (#2552) — however its reason or its sub-second string moves (#3222). A different
    reset is another exclusion, and wakes.

    `seated` is the seat generation the session was already handed. Every new hold is told the
    seat first, so a hold that ended on it again ended before the words queued behind it, on
    every reconnect, and the seat went deaf (#5619); the same generation wakes nothing more."""
    frame = _frame(line)
    if frame is None:
        return False
    if seated is not None and seat_of(line) == seated:
        return False
    if frame.get("kind") == "usage":
        found = exclusion(line)
        return found is not None and not same_exclusion(found, seen)
    return frame.get("kind") in ACTS or (frame.get("kind") == "closed" and frame.get("why") == "revoked")


def last_exclusion(frames: Path) -> datetime | str | None:
    """The exclusion an earlier run already woke the session for, since each `--until-event` run
    is a new process: the newest one recorded, or None when a lifted one came after it."""
    try:
        lines = frames.read_bytes().decode(errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if lifted(line):
            return None
        if (found := exclusion(line)) is not None:
            return found
    return None


def last_seat(frames: Path) -> int | None:
    """The newest seat generation the record holds: the one an earlier hold was handed."""
    try:
        lines = frames.read_bytes().decode(errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if (generation := seat_of(line)) is not None:
            return generation
    return None


def say_key(rid: str, line: str) -> str | None:
    """What names one handing-over of a say, or None for any other line. It is the process's that was
    handed it: a replacement never read it. A member's request keeps its id when it is addressed
    again, under a new directive, and that one wakes again."""
    frame = _frame(line)
    if not frame or frame.get("kind") != "say" or not frame.get("id"):
        return None
    return f"{rid} {frame['id']} {frame.get('directive') or ''}".rstrip()


def handed_path(frames: Path) -> Path:
    """The says `--until-event` has ended on. Not the frame record: a plugin's hold records says
    nobody was handed, and the record's trimming would forget one a stream still replays."""
    return frames.with_suffix(".handed")


def handed_before(frames: Path) -> list[str]:
    try:
        return handed_path(frames).read_text(errors="replace").splitlines()
    except OSError:
        return []


def remember_handed(frames: Path, key: str) -> None:
    """Appended, so that two holds at once each keep the other's."""
    try:
        with os.fdopen(os.open(handed_path(frames), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as f:
            f.write(f"{key}\n")
    except OSError as e:
        print(f"cannot remember the say handed over, so its replay ends the next hold too: {e}", file=sys.stderr)


def wake_mode(argv: list[str]) -> tuple[str | None, list[str]]:
    """(`plugin` when `--wake plugin` is given, `plugin-frames` when `--wake plugin-frames` is;
    else None; the arguments without it)."""
    if "--wake" not in argv:
        return None, argv
    i = argv.index("--wake")
    if argv[i + 1:i + 2] not in (["plugin"], ["plugin-frames"]):
        raise Refused("--wake takes plugin or plugin-frames")
    return argv[i + 1], argv[:i] + argv[i + 2:]


def options(argv: list[str]) -> tuple[str | None, str | None, int | None, str | None]:
    """(provider, provider session, pid, session), the flags `bind.py` takes — this holds for
    the incarnation that command binds, so it asks for the same three."""
    provider = psession = session = None
    pid = None
    args = [a for a in argv if a not in ("--until-event", "--service")]
    while args and args[0].startswith("-"):
        flag = args.pop(0)
        if flag not in ("--provider", "--provider-session", "--pid"):
            raise Refused(f"no such flag: {flag}")
        if not args or args[0].startswith("-"):
            raise Refused(f"{flag} takes a value")
        value = args.pop(0)
        if flag == "--provider":
            provider = value
        elif flag == "--provider-session":
            psession = value
        elif flag == "--pid":
            pid = pid_arg(value)
    if args:
        session = args.pop(0)
    if args:
        raise Refused("one session name at most")
    return provider, psession, pid, session


def who(ws: Path, h: harness_mod.Harness, psession: str | None, pid: int | None,
        session: str | None) -> tuple[str, str, str, str]:
    """(session, token, runtime id, provider session) — the enrollment of the process this runs
    inside."""
    psession, rid = incarnation(psession, pid, h.provider)
    try:
        name, token = own_enrolment(ws, psession, session)
    except Refused as why:
        raise Unenrolled(str(why)) from None
    if sum(1 for rec in records(ws).values() if rec.get("provider_session") == psession) > 1:
        # The module's lookup named whichever record sorted first; two minted for one session —
        # a detached name's outliving it — are the enrolment's to tell apart, and the hold keeps
        # the one Go admits (#5661). Its answer names the session; the token is the record's,
        # read again now that the refused ones are dropped.
        import connect
        admitted = connect.reconciled(ws, psession, pid, h)
        if admitted is not None:
            name = admitted[0]
            token = own_enrolment(ws, psession, name)[1]
    return name, token, rid, psession


class Unenrolled(Refused):
    """No enrolment here is this session's: holding again cannot mint one (#5641)."""


def told(kind: str, **fields: object) -> None:
    """One line of the plugin protocol on stdout, beside the frames' own (#5641)."""
    sys.stdout.write(json.dumps({"id": None, "kind": kind, "wakes": False, **fields}) + "\n")
    sys.stdout.flush()


def present(ws: Path, psession: str, rid: str, provider: str) -> None:
    """Spool this process's presence for the agent to relay, which makes a resumed process that
    has fired no hook yet an observed incarnation Go will bind (`supervision.WITNESSED`). One
    file per incarnation, however often the plugin asks, named for the provider it holds for."""
    key = "present-" + hashlib.sha256(f"{psession} {rid}".encode()).hexdigest()[:32]
    spool.admit_at(spool.spool_dir(ws), key, {
        "v": 4, "source": provider, "session": psession, "runtime_id": rid, "event": "Present",
        "occurrence": key, "observed_at": datetime.now(timezone.utc).isoformat()})


def rebound(ws: Path, session: str, token: str, psession: str, rid: str, pid: int | None,
            provider: str, project: Path) -> str | None:
    """None once this process is bound to the session's own enrolment, else the refusal. A bind
    mints nothing: Go refuses it for an enrolment that was retired or detached, so a plugin's
    hold revives no session (#5641). Its answer is said either way. Bound, it hands over its
    pane as connect does, or its VS Code tab as a turn's end does: the targeting Go holds names the
    earlier incarnation, and a wake, control or retire is refused it until this one's is posted
    (#5733, #5743)."""
    try:
        answer, _ = bind(session, token, psession, pid, provider, ws)
    except (Refused, Undetermined) as why:
        answer = str(why)
    print(f"the stream named a runtime {session} is not bound to; rebinding: {answer}", file=sys.stderr)
    if answer.startswith("bound:"):
        for hand_over in (hand_over_pane, hand_over_tab) if pid is not None else ():
            if missed := hand_over(ws, provider, psession, rid, pid, project):
                print(missed, file=sys.stderr)
        return None
    code = REFUSAL_CODE.search(answer)
    if code and code.group(1) == "incarnation-unobserved":
        present(ws, psession, rid, provider)
    return code.group(1) if code else answer


def frame_path(ws: Path, session: str) -> Path:
    """The private, per-session record of complete stream data frames."""
    name = hashlib.sha256(session.encode()).hexdigest()[:32]
    return ws / ".claude" / "steering-frames" / f"{name}.ndjson"


def holding_dir(ws: Path, session: str) -> Path:
    """Where live holds for `session` announce themselves, one file each.

    Nothing else records it: a session is reachable only while it holds, and the fact was
    readable only by watching whether a frame ever arrived (#1506). One file per process
    rather than one naming the newest: two holds may run at once, and a single file would have
    the second's exit report the first as dark.
    """
    name = hashlib.sha256(session.encode()).hexdigest()[:32]
    return ws / ".claude" / "steering-frames" / f"{name}.holding"


def holding(ws: Path, session: str) -> bool:
    """That a hold for `session` is running on this machine now.

    Each holder keeps an exclusive lock on its own file for as long as it holds, so the
    question is asked of the kernel rather than of the process table: a lock is released when
    the process ends however it ends, and it cannot be inherited by whatever is given that pid
    next. Identifying a holder by its pid — with or without a start time beside it, which `ps`
    reports only to the second — left a reused pid answering for the session that died.

    A file nothing holds is that session's own leavings, and goes. Every uncertainty answers
    False: the remedy is to arm a hold, and arming a second is harmless where believing a dark
    session is held is not.
    """
    live = False
    try:
        marks = list(holding_dir(ws, session).iterdir())
    except OSError:
        return False
    for mark in marks:
        try:
            with open(mark, "a+") as file:
                try:
                    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    live = True       # somebody is holding it, which is the whole question
                    continue
                mark.unlink()
        except OSError:
            continue
    return live


def still_named(path: Path, file) -> bool:
    """That `path` still leads to the open file, rather than to nothing or to a newer one.

    `holding` clears what nothing holds, so between a holder's open and its lock it may take
    that lock and unlink — leaving the holder with a locked inode no name reaches, and the
    session reading as dark for the rest of its life.
    """
    try:
        return os.stat(path).st_ino == os.fstat(file.fileno()).st_ino
    except OSError:
        return False


@contextlib.contextmanager
def held(ws: Path, session: str):
    """Announce this process as a holder, for exactly as long as it holds.

    The lock is what says so, and the kernel drops it when this process ends — including when
    it is killed outright, which is the case a file left behind cannot speak for.
    """
    path = holding_dir(ws, session) / str(os.getpid())
    file = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Open, lock, then check the name still leads to the file we locked. `holding` clears
        # what nothing holds, and between this open and this lock it may have taken the lock
        # and unlinked — leaving us holding an inode with no name, and the session reading as
        # dark for as long as it holds. Locking again under the new name settles it.
        for _ in range(5):
            file = open(path, "a+")
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if still_named(path, file):
                break
            file.close()
            file = None
        else:
            yield        # never settled: rather than claim a hold nothing can read, say nothing
            return
    except OSError:
        if file is not None:
            file.close()
        yield            # a hold that cannot say so still holds; it is only unreadable
        return
    try:
        yield
    finally:
        try:
            path.unlink()
        except OSError:
            pass
        file.close()


def recording(frames: Path):
    try:
        frames.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(frames, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.chmod(frames, 0o600)
        except OSError:
            os.close(fd)
            raise
        return os.fdopen(fd, "ab", buffering=0)
    except OSError as e:
        print(f"cannot record stream frames at {frames}: {e}", file=sys.stderr)
        return None


def say_read(port: int, session: str, raw: bytes) -> None:
    """Tell the agent a say this stream line carries is read, as `read_say` does (#1550)."""
    if not raw.startswith(b"data: "):
        return
    try:
        e = json.loads(raw[6:].decode(errors="replace"))
    except ValueError:
        return
    fid = spool.owed_id(e)
    if fid is None:
        return
    read_say(port, session, fid)


def read_say(port: int, session: str, fid: str) -> bool:
    """Tell the agent this say is read, so the orchestrator's spool lets it go (#1550), answering
    whether the report arrived.

    Only the reader can attest a read. The agent used to post the receipt when it yielded the
    frame, which is when the ASGI server took it, not when anything read it — so a say handed to
    a stream closing in that same instant was deleted unread. Best-effort and never fatal: a
    receipt that does not arrive leaves the say spooled, and the next hold is handed it again,
    which is the safe direction.

    The response body is read, not just the absence of an exception: the agent's own local
    check can pass while its forwarded report to the orchestrator fails (#1723), and a `200`
    with `"received": false` is that failure — silent to a caller that only watches for a raised
    exception, exactly as invisible as the timeout this same line already prints for."""
    body = json.dumps({"session": session, "id": fid}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/steering/read", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        # bound: a loopback post to the local agent; a miss prints 'not reported' and returns False, so the say is returned again
        with door.send(req, timeout=5) as resp:
            reply = json.loads(resp.read())
    except Exception as ex:
        print(f"the read of {fid} was not reported: {type(ex).__name__}", file=sys.stderr)
        return False
    if not isinstance(reply, dict) or not reply.get("received"):
        print(f"the read of {fid} was not reported: {reply}", file=sys.stderr)
        return False
    return True


def read_through_path(frames: Path) -> Path:
    """Where the plugin's reader says how far it has taken the record: the id of the last frame its
    last read offered (#13367). One id, not a second record."""
    return frames.with_suffix(".read")


def taken(frames: Path, fid: str) -> bool:
    """The plugin's reader took the record through the frame fid, or, with none, found the record
    empty. Answers whether the hold was told: the last word stands where it could not be, and the
    hold keeps what stands after that."""
    try:
        frames.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(read_through_path(frames), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(fid)
        return True
    except OSError as e:
        print(f"cannot say the record was taken through {fid or 'an empty record'}: {e}", file=sys.stderr)
        return False


# What a plugin's record keeps past its cap for a reader that has not taken its frames: the door
# hands a session at most 64 unsettled says of each class (SayRecipientMax), 4,096 bytes of text
# each, beside what else it may be owed.
MAX_FRAME_OWED_BYTES = 512 * 1024


def owed_line(line: str) -> bool:
    """Whether a plugin's reader can be owed a line of the record: a frame with an id, of a kind
    its tool hands over, or a usage frame that excludes. It is told of no other and returns none,
    so a trim drops those by age as it always did."""
    frame = _frame(line)
    if not frame or not isinstance(frame.get("id"), str):
        return False
    kind = frame.get("kind")
    return (kind in ACTS
            or (kind == "closed" and frame.get("why") == "revoked")
            or (kind == "usage" and exclusion(line) is not None))


def unoffered(old: bytes, frames: Path) -> set[int] | None:
    """The lines of a plugin's record its reader has not been offered, by place in old: those after
    the line its last read returned last, and every line where that one is gone (trimmed before
    now, or the record was empty when the reader came). Of those, only what the reader can be owed
    (`owed_line`), the newest first up to MAX_FRAME_OWED_BYTES. None where no reader has said, so
    a record no reader marks trims by age as it always did.

    The word never passes a frame the reader was not offered: it is the last frame a read
    returned, and one recorded after that read's ledger was taken comes after every frame that
    read returned."""
    said = ""
    try:
        said = read_through_path(frames).read_text().strip()
    except OSError:
        return None
    lines = old.splitlines(keepends=True)
    first = 0
    if said and fid_ok(said):
        for i, line in enumerate(lines):
            frame = _frame(line.decode(errors="replace"))
            if frame and frame.get("id") == said:
                first = i + 1
                break
    keep, size = set(), 0
    for i in reversed(range(first, len(lines))):
        if not owed_line(lines[i].decode(errors="replace")):
            continue
        if size + len(lines[i]) > MAX_FRAME_OWED_BYTES:
            break
        keep.add(i)
        size += len(lines[i])
    return keep


def fid_ok(fid: str) -> bool:
    return bool(fid) and not any(c.isspace() for c in fid) and len(fid) <= 200


def trimmed_record(old: bytes, size: int, keep: set[int] | None) -> bytes:
    """The newest complete frames of old that fit half the cap beside size more, and every line of
    keep's however old or large: those are still owed to the plugin's reader, and dropping one
    strands the pointer at it. Keeping them can take the record past the cap; dropping them loses
    the frame outright (pluginhold.go trimmedRecord, the agent's own record of a module's)."""
    lines = old.splitlines(keepends=True)
    fitting, kept = set(), size
    for i in reversed(range(len(lines))):
        if kept + len(lines[i]) > MAX_FRAME_RECORD_BYTES // 2:
            break
        fitting.add(i)
        kept += len(lines[i])
    return b"".join(line for i, line in enumerate(lines) if i in fitting or keep is not None and i in keep)


def record(recorded, frames: Path, raw: bytes, plugin: bool = False):
    """Append one frame; the handle to keep writing to, or None when recording has to stop.

    At the cap the record is trimmed to the newest complete frames that fit, written beside it and
    renamed over it, so a reader opening the path reads the old record or the trimmed one, and a
    reader already in the old file keeps all of it (#1135). A plugin's record also keeps, past the
    cap and within a bound, what its reader can still be owed (#13367): the reader's text is this
    record alone, so a frame trimmed before it was offered could never be shown, while the
    pointer at it went on waking the session. `unoffered` says what, and how much."""
    try:
        if frames.stat().st_size + len(raw) > MAX_FRAME_RECORD_BYTES:
            old = frames.read_bytes()
            spool.write_atomic(frames, trimmed_record(old, len(raw), unoffered(old, frames) if plugin else None),
                               mode=0o600)
            close_recording(recorded)
            recorded = recording(frames)
            if recorded is None:
                return None
        recorded.write(raw)
    except OSError as e:
        print(f"cannot record stream frames at {frames}: {e}", file=sys.stderr)
        return None
    return recorded


def recording_lost(plugin: bool) -> int | None:
    """What a hold does when its recording gives up part-way: another hold carries on, since the
    record is only recovery evidence; a plugin hold exits 4, because the module's tool reads its
    frames from the record and would be pointed at frames it cannot find."""
    if not plugin:
        return None
    print("the recording of stream frames stopped; a plugin hold ends for its module to start "
          "another", file=sys.stderr)
    return 4


def close_recording(recorded) -> None:
    try:
        recorded.close()
    except OSError:
        pass


def hold(port: str, session: str, token: str, rid: str, frames: Path, until: bool = False,
         service: bool = False, workspace: Path | None = None,
         plugin: bool | str = False,
         lapsed: Callable[[], str | None] | None = None, config: Path | None = None,
         rebind: Callable[[], str | None] | None = None) -> int:
    """Open the stream and yield its frames, reopening transport failures.

    A 503
    (no uplink) and a dead connection clear on their own, so they reopen — said once, when
    the failure begins, and not on every attempt while it lasts.

    `plugin` is a plugin hold: True for the module's own, or the wake its holder declared
    (`plugin-frames`, a plugin that cannot start a turn) — the declared value is what the
    stream's X-Steering-Wake carries. It prints a line per frame in
    place of the frame, returns 3 on a revoked hold, and refuses to hold without a recording.
    `lapsed` is asked on every line read, keepalives included, and a reason it gives ends the
    hold with 4 for the plugin to refresh and restart, otherwise 1. `config` is the session's Claude config directory, which the agent reads the
    session's transcript under: it runs outside the session's environment and cannot know it.
    `rebind` binds this process's runtime to the session's own enrolment, once, when the stream
    refuses a runtime the enrolment is not bound to: a resumed or restarted process (#5641). A
    plugin hold says `held` when coordination admits it, and `refused` before it ends on a
    refusal, with whether holding again can outlive it.
    """
    url = f"http://127.0.0.1:{port}/steering/session/{session}/stream"
    declared = plugin if isinstance(plugin, str) else ("plugin" if plugin else None)
    quiet = False    # the standing failure has been named; naming it every attempt is noise
    wait = REOPEN_AFTER
    seen = last_exclusion(frames)
    seated = last_seat(frames)
    handed = handed_before(frames) if until else []
    pending = {}
    recorded = recording(frames)
    if plugin and recorded is None:
        return 1     # `recording` said why; the frames tool would have nothing to read
    # A plugin hold is its holder's child: once that holder is gone, nothing reads what it holds,
    # and an orphan that holds on keeps the session's recording and reopens its stream for no one
    # — the next holder is refused the recording and the desk sees the hold come and go (#7859's
    # sibling on a ZCode session, 2026-10-20).
    parent = os.getppid() if plugin else None
    if parent == 1:
        print("the plugin that started this hold is already gone; nothing would read it", file=sys.stderr)
        return 4
    try:
        while True:
            req = urllib.request.Request(url, headers={"X-Steering-Session": token,
                                                       "X-Steering-Runtime": rid,
                                                       "X-Steering-Wake": (declared if declared else
                                                                           "service" if service else
                                                                           "event" if until else "monitor"),
                                                       **({"X-Steering-Config-Dir": path_header(config)} if config else {}),
                                                       # A sandboxed launch's hold is admitted on its bearer (#10265).
                                                       **({"Authorization": f"Bearer {door.launch_bearer()}"}
                                                          if door.launch_bearer() else {}),
                                                       **(workspace_header(workspace) if workspace else {})})
            try:
                with door.send(req, timeout=HOLD_READ) as r:
                    quiet = False   # a fresh open: the next failure is worth naming again
                    wait = REOPEN_AFTER
                    for raw in r:
                        line = raw.decode(errors="replace")   # the response iterates as bytes
                        why = lapsed() if lapsed else None
                        if parent is not None and os.getppid() != parent:
                            why = "the plugin that started this hold is gone; nothing reads it"
                        if why:
                            print(why, file=sys.stderr)
                            return 4 if plugin else 1
                        if raw.startswith(b"data: ") and recorded:
                            recorded = record(recorded, frames, raw, plugin=bool(plugin))
                            if recorded is None and (lost := recording_lost(plugin)):
                                return lost
                            # After the record, so a receipt is never sent for a say this
                            # machine did not keep. A plugin hold does not receipt at all: the
                            # recording is the plugin's hands, not the session's, and the frames
                            # tool receipts a say when it returns it (#7136) — until then the
                            # say stays spooled, which is what tells the platform the session
                            # has not read it.
                            if not plugin and not (until and is_inform(line)):
                                say_read(port, session, raw)
                        if line.startswith(": keepalive") or not line.strip():
                            continue
                        if plugin and line.startswith(": connected "):
                            try:
                                admitted = json.loads(line[line.index("{"):])
                            except ValueError:
                                admitted = {}
                            # The session is named beside the hold: the module's own lookup
                            # picked the name before the enrolment reconciled a retained one
                            # (#5661), and its frames and its next arm follow the admitted name.
                            told("held", hold=admitted.get("hold_id"), session=session)
                            continue
                        wakes, found = acts(line, seen, seated), exclusion(line)
                        seen = None if lifted(line) else seen if found is None else found
                        if (generation := seat_of(line)) is not None:
                            seated = generation
                        # A stream replays a say until it is settled, which a refused receipt
                        # never does and a request's only its answer: once handed over, it ends
                        # no further hold, or the session re-arms into it forever.
                        key = say_key(rid, line)
                        if until and key in handed:
                            wakes = False
                        if plugin:
                            frame = _frame(line)
                            if frame is None:
                                print(line, end="", file=sys.stderr, flush=True)
                                continue
                            # `id` is stamped on every frame the orchestrator hands an agent, of
                            # every kind; a `closed` frame may carry none.
                            kind = frame.get("kind")
                            sys.stdout.write(json.dumps({"id": frame.get("id"), "kind": kind, "wakes": wakes,
                                                         **({"inform": True} if is_inform(line) else {})}) + "\n")
                            sys.stdout.flush()
                            if kind == "closed" and frame.get("why") == "revoked":
                                return 3
                            continue
                        if until and is_inform(line):
                            pending[_frame(line).get("id") or raw] = raw
                            continue
                        if until and not wakes:
                            print(line, end="", file=sys.stderr, flush=True)
                            continue
                        if until:
                            for buffered in pending.values():
                                sys.stdout.write(buffered.decode(errors="replace"))
                        sys.stdout.write(line)
                        sys.stdout.flush()
                        if until:
                            for buffered in pending.values():
                                say_read(port, session, buffered)
                            if key:
                                remember_handed(frames, key)
                            return 0
            except urllib.error.HTTPError as e:
                try:
                    body = json.loads((e.read() or b"{}").decode(errors="replace"))
                except ValueError:
                    body = {}
                if not isinstance(body, dict):
                    body = {"refused": body}
                why = body.get("refused")
                if e.code == 403 and why in REBINDS and rebind:
                    refused, rebind = rebind(), None
                    if refused is None:
                        continue
                    why = refused
                # An empty workspace registry can be an agent still starting.
                if e.code == 403 or (e.code == 404 and isinstance(body.get("serves"), list) and body["serves"]):
                    serves = f" The agent serves {body['serves']}." if body.get("serves") else ""
                    if plugin:
                        cures = why in CURABLE
                        told("refused", why=f"refused {e.code}: {why}.{serves}", retry=cures,
                             **({} if cures else {"remedy": STOPPED_REMEDY}))
                    print(f"refused {e.code}{f': {why}' if why else ', with no reason given'}.{serves} "
                          f"The agent at 127.0.0.1:{port} refused the hold for session {session}, and holding "
                          f"again will not change that: run /2mw2lt:connect, then hold this stream again",
                          file=sys.stderr if plugin else sys.stdout)
                    return 1
                if not quiet:
                    print(f"the stream at 127.0.0.1:{port} was refused {e.code}"
                          f"{f': {why}' if why else ''}; reopening", file=sys.stderr)
                    quiet = True
            except BrokenPipeError:
                # Whoever reads this hold's lines has gone: reopening would hold for no one.
                with contextlib.suppress(OSError, ValueError):
                    os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
                print("the reader of this hold is gone; it ends", file=sys.stderr)
                return 4 if plugin else 1
            except Exception as e:
                if not quiet:
                    print(f"the stream at 127.0.0.1:{port} answered {type(e).__name__}: {e}; "
                          f"reopening", file=sys.stderr)
                    quiet = True
            sleep(wait)
            wait = min(wait * 2, 60.0)
    finally:
        if recorded:
            close_recording(recorded)


def holds_line(frames: Path) -> bool:
    """Whether the recording holds a frame line yet."""
    try:
        return any(line.startswith(b"data: ") for line in frames.read_bytes().splitlines())
    except OSError:
        return False


def check_told_args(args: list[str], flag: str) -> int | None:
    """Whether `args` are `<session> [<id>]`, a client's form that tells where the reader took the
    record: the diagnosis where they are not, in the client's own words for a misplaced flag, and
    None where they are."""
    if len(args) >= 2 and args[1].startswith("-"):
        return error("hold", f"no such flag: {args[1]}")
    if len(args) not in (2, 3) or (len(args) == 3 and (args[2].startswith("-") or not fid_ok(args[2]))):
        return error("hold", f"{flag} takes a session name, and the id of the frame its reader last took")
    return None


def frame_path_answer(args: list[str]) -> int:
    """`--frame-path <session> [<id>]`: the recording's path (#13367), a lookup that fails no read.
    With an id, the plugin's reader says first, best-effort, that it took the record through that
    frame, the last one its read returned; a reader that holds its stream again only once the hold
    is told goes by `--took-through`, which answers that. With none, a record that holds no line
    yet is said to be empty: nothing recorded can have been offered, so the frames after it that
    the reader can be owed are kept (`unoffered` says which, and how much). A record that holds
    lines and a reader that names none leave the last word standing."""
    told = check_told_args(args, "--frame-path")
    if told is not None:
        return told
    try:
        ws = required_workspace_root(project_dir())
    except Refused as why:
        print(str(why), file=sys.stderr)
        return 1
    frames = frame_path(ws, args[1])
    if len(args) == 3:
        taken(frames, args[2])
    elif not holds_line(frames):
        taken(frames, "")
    print(frames)
    return 0


def took_through_answer(args: list[str]) -> int:
    """`--took-through <session> [<id>]`: the plugin's reader tells where it took the record, at once
    and not only with the next read's lookup, and must know whether the hold was told (#13367). The
    id is the last frame its read returned last; with none, the reader vouches for no line, and
    every line it can be owed is kept (`unoffered`). Exits 0 once the word is written, and 1 where
    it could not be, saying why: a reader that asks for a frame its recording lacks holds its
    stream again only once the word stands, so that what is handed again lands after it and is
    kept. A lookup that carried the word says nothing of this, and fails no read."""
    told = check_told_args(args, "--took-through")
    if told is not None:
        return told
    try:
        ws = required_workspace_root(project_dir())
    except Refused as why:
        print(str(why), file=sys.stderr)
        return 1
    frames = frame_path(ws, args[1])
    if not taken(frames, args[2] if len(args) == 3 else ""):
        return 1
    print(frames)
    return 0


def workspace_answer(args: list[str], what: str,
                     answer: Callable[[Path, str], object]) -> int:
    """`<flag> <value>`: print what `answer` says of the workspace this client resolves, and
    nothing when it says nothing."""
    if len(args) != 2:
        return error("hold", f"{args[0]} takes one {what}")
    if args[1].startswith("-"):
        return error("hold", f"no such flag: {args[1]}")
    try:
        ws = required_workspace_root(project_dir())
    except Refused as why:
        print(str(why), file=sys.stderr)
        return 1
    try:
        found = answer(ws, args[1])
    except ValueError as why:
        return error("hold", str(why))
    if found:
        print(found)
    return 0


def plugin_pid(h: harness_mod.Harness, psession: str | None) -> int:
    """The harness process for a plugin hold: the one the harness names, as any hold reads it,
    and otherwise this process's parent, since the module spawns this hold directly."""
    try:
        _, pid = h.whoami()
        if pid is None and psession and h.harness_pid is not None:
            pid = h.harness_pid(psession)
    except Undetermined:
        pid = None
    return pid or os.getppid()


def main(argv: list[str]) -> int:
    try:
        args = current_args("hold", argv)
    except ValueError as why:
        return error("hold", str(why))
    if help_requested("hold", argv):
        print(script_help("hold", topic=argv[0] if len(argv) == 2 else None))
        return 0
    # Each names a fact of the workspace this client resolves, so the module keeps no copy of
    # the rule: the recording, the holder claim's path, and the enrolment of a provider session.
    # One tells the hold's recording where its reader took it, and answers whether it was told.
    if args[:1] == ["--session-of"]:
        if len(args) not in (2, 3):
            return error("hold", "--session-of takes one provider session and an optional session name")
        if len(args) == 3 and args[2].startswith("-"):
            return error("hold", f"no such flag: {args[2]}")
        return workspace_answer(args[:2], "provider session", lambda ws, ps: minted_name(
            {name: rec for name, rec in records(ws).items() if len(args) == 2 or name == args[2]}, ps))
    if args[:1] == ["--harness-pid"]:
        # The process that ran this client directly, which is the harness when its module does (#13468).
        if len(args) != 1:
            return error("hold", "--harness-pid takes nothing")
        print(os.getppid())
        return 0
    if args[:1] == ["--frame-path"]:
        return frame_path_answer(args)
    if args[:1] == ["--took-through"]:
        return took_through_answer(args)
    for flag, what, answer in (("--claim-path", "provider session", holder.claim_path),
                               ("--plugin-state", "provider session", holder.describe)):
        if args[:1] == [flag]:
            return workspace_answer(args, what, answer)
    if args[:1] == ["--read-say"]:
        # The frames tool's receipt of a say it returned, on a stream a plugin holds (#7136). A
        # report that does not arrive exits nonzero, so the tool returns the say again.
        if len(args) != 3 or args[1].startswith("-") or args[2].startswith("-"):
            return error("hold", "--read-say takes a session name and a say's id")
        try:
            required_workspace_root(project_dir())
        except Refused as why:
            print(str(why), file=sys.stderr)
            return 1
        return 0 if read_say(agent_port(project_dir()), args[1], args[2]) else 1
    try:
        wake, args = wake_mode(args)
    except Refused as why:
        return error("hold", str(why))
    plugin = wake   # a plugin hold: the module's own ("plugin") or the frames server's
    if sum(("--until-event" in args, "--service" in args, bool(plugin))) > 1:
        return error("hold", "--until-event, --service and --wake are alternatives")
    try:
        provider, psession, pid, session = options(args)
        h = harness_of(provider)   # the provider named, or the one that says this is its session
    except Refused as why:
        return error("hold", str(why))
    project = project_dir()
    with contextlib.ExitStack() as arming:
        try:
            if not h.holds:
                raise Refused(f"a {h.provider} session is reached by injection; do not hold a stream")
            ws = required_workspace_root(project)
            pid = pid or (plugin_pid(h, psession) if plugin else None)
            session, token, rid, psession = who(ws, h, psession, pid, session)
            # One carrier per session: a hold armed by hand revokes the plugin's, which then waits
            # for it to end (#15587). The claim says which plugin carries one, whatever the harness.
            if not plugin and "--service" not in args and holder.holds(ws, psession):
                state = holder.describe(ws, psession) or "The 2mw2lt plugin carries this session's stream."
                raise Refused(f"refused: {state}" + ("" if "Arm no hold" in state else " Arm no hold yourself."))
            if plugin and not holder.fresh(ws, psession):
                raise Refused(f"refused: no fresh holder claim for {psession}; "
                              f"the plugin's module starts this hold")
            # Announced as soon as there is a session to announce, and before the agent is
            # asked anything: a `Stop` firing in that window would otherwise refuse a turn
            # that had already armed this hold, and be answered with a second one.
            arming.enter_context(held(ws, session))
            port = agent_port(project)
            # A plugin owns reopening: probing an unavailable agent here would exit as a
            # permanent refusal before the transport loop gets a chance to recover. A session's
            # own hold owns it the same way: a port nothing answers on is armed, and the
            # transport loop reopens until the agent answers (#5974); only an agent naming
            # another workspace still refuses here, that diagnosis being real.
            if not plugin:
                port, why = agent_says(port, ws, session, silent_ok=True)
                if why:
                    if port is None:
                        raise Refused(why)
                    print(why, file=sys.stderr)
        except (Refused, Undetermined) as why:
            if plugin:
                ended = isinstance(why, Unenrolled)
                told("refused", why=str(why), retry=not ended, **({"remedy": STOPPED_REMEDY} if ended else {}))
            print(str(why), file=sys.stderr)
            return 1
        until = "--until-event" in args
        service = "--service" in args
        said = sys.stderr if until or plugin else sys.stdout
        print(f"holding {session} at 127.0.0.1:{port} as {rid}", file=said)
        frames = frame_path(ws, session)
        print(f"frames: {frames}", file=said)
        lapsed = (lambda: None if holder.fresh(ws, psession) else
                  f"the holder claim for {psession} is no longer fresh; this hold ends so the "
                  f"plugin's module can refresh its claim and restart it") if plugin else None
        return hold(port, session, token, rid, frames, until, service, ws, plugin, lapsed,
                    h.config_dir() if h.provider == "claude" else None,
                    rebind=(lambda: rebound(ws, session, token, psession, rid, pid, h.provider, project)) if plugin else None)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(0)
