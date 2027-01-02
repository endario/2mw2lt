"""Session vitals (doc 30): what a harness says about itself, right now.

Distinct from supervision, which establishes whether a session is *answerable*. Vitals
establish what it *is* — which model, how many tokens it is carrying, on what branch — so the
board can draw a session rather than a placeholder.

Every figure is one the harness itself wrote: Claude Code into its transcript, Codex into the
rollout the agent reads from outside the session (doc 47 §4). Nothing is estimated. The
occupancy denominator is published only where the harness states it — Codex names the window on
every turn and Claude Code names it nowhere — and where it is absent the console supplies one
(doc 30 §5).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import threading
import time
from datetime import datetime
from pathlib import Path

from wire_instants import is_instant

V = 1
SOURCE = "claude"
TAIL = 256 * 1024  # bytes read from the end of a transcript; a long session's file is unbounded

_REQUIRED = {"v", "source", "source_version", "provider_session", "observed_at"}
# Claude Code's own permission modes; anything else is a string this does not recognise.
PERMISSION_MODES = {"acceptEdits", "auto", "bypassPermissions", "default", "dontAsk", "plan"}
# `off` was Goose's, resolved as `thinking_effort` (doc 58 §5), and the records that hold it
# outlive the harness (#6908). The set refuses garbage rather than naming one harness's levels,
# and a whole record is refused for a value outside it.
EFFORTS = {"off", "low", "medium", "high", "xhigh", "max"}


def tail(path: Path, limit: int = TAIL) -> str:
    """The last `limit` bytes of a file, from the first line boundary inside them.

    A tail that starts mid-record would parse as garbage, so the leading partial line is
    dropped — unless the whole file fits, where there is no partial line to drop.
    """
    with open(path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        f.seek(max(0, size - limit))
        blob = f.read()
    text = blob.decode("utf-8", "replace")
    if size > limit:
        _, sep, rest = text.partition("\n")
        return rest if sep else ""
    return text


def last_assistant(text: str) -> dict | None:
    """The last complete assistant entry in a transcript tail, or None.

    Read backwards so a session with thousands of entries costs the same as one with ten,
    and so a torn final line — a transcript being appended to as this runs — is skipped
    rather than failing the read.
    """
    # `split`, never `splitlines`: the latter also breaks on U+2028, U+2029, U+0085 and \r,
    # and JavaScript's JSON.stringify leaves those unescaped inside a string — so a transcript
    # line containing one would be torn in half here while `tail` and the file itself still
    # counted it as one, and the entry before it would be published as the current reading.
    for line in reversed(text.split("\n")):
        if '"assistant"' not in line:
            continue  # cheaper than parsing every user entry and attachment on the way past
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("type") == "assistant" and isinstance(e.get("message"), dict):
            return e
    return None


def _tokens(usage: dict) -> dict:
    """The turn's token figures, each as the harness reported it.

    `input` is Claude Code's own definition of what occupies the context window — the sum of
    the uncached input, the cache it wrote and the cache it read — and the cache halves are
    kept beside it because that sum hides which of them moved.
    """
    out = {"input": (usage.get("input_tokens") or 0)
                    + (usage.get("cache_creation_input_tokens") or 0)
                    + (usage.get("cache_read_input_tokens") or 0),
           "output": usage.get("output_tokens") or 0,
           "cache_read": usage.get("cache_read_input_tokens") or 0,
           "cache_creation": usage.get("cache_creation_input_tokens") or 0}
    thinking = (usage.get("output_tokens_details") or {}).get("thinking_tokens")
    if isinstance(thinking, int):
        out["thinking"] = thinking
    return {k: v for k, v in out.items() if isinstance(v, int)}


def _enum(value: object, allowed: set[str]) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def _count(value: object) -> int | None:
    return len(value) if isinstance(value, list) else None


def _hostname() -> str | None:
    """This machine's name, trimmed of the `.local` a Bonjour name carries."""
    try:
        name = socket.gethostname()
    except OSError:
        return None
    name = (name or "").removesuffix(".local")
    return name if name and len(name) <= 200 else None


def read(entry: dict | None, hook: dict, observed_at: str, source_version: str) -> dict | None:
    """One vitals record from a transcript's last assistant entry and the hook that found it.

    None when the payload carries no session, or when the transcript yielded no assistant
    entry — a session that has not answered yet has no vitals, which is not the same fact as
    a session with zero tokens.
    """
    sid = hook.get("session_id")
    if not isinstance(sid, str) or not sid or entry is None:
        return None
    message = entry.get("message") or {}
    usage = message.get("usage") or {}
    out = {"v": V, "source": SOURCE, "source_version": source_version,
           "provider_session": sid, "observed_at": observed_at}
    # The machine's own name. A node id tells two machines apart; it does not tell the owner
    # which of theirs they are looking at, and only the machine itself knows.
    host = _hostname()
    if host:
        out["hostname"] = host
    for key, value in (("model", message.get("model")),
                       ("branch", entry.get("gitBranch")),
                       ("cwd", entry.get("cwd")),
                       ("entrypoint", entry.get("entrypoint")),
                       ("stop_reason", message.get("stop_reason")),
                       ("agent_type", hook.get("agent_type"))):
        if isinstance(value, str) and value and len(value) <= 200:
            out[key] = value
    if isinstance(usage, dict) and usage:
        out["tokens"] = _tokens(usage)
    mode = _enum(hook.get("permission_mode"), PERMISSION_MODES)
    if mode:
        out["permission_mode"] = mode
    effort = _enum((hook.get("effort") or {}).get("level") if isinstance(hook.get("effort"), dict)
                   else entry.get("effort"), EFFORTS)
    if effort:
        out["effort"] = effort
    for key, value in (("background_tasks", _count(hook.get("background_tasks"))),
                       ("session_crons", _count(hook.get("session_crons")))):
        if isinstance(value, int):
            out[key] = value
    return out


def of_entry(entry: dict | None, hook: dict, restated: bool = False) -> dict | None:
    """The record a transcript's last assistant entry states, or None when there is none.

    `restated` is a reading taken with no turn behind it, so it carries the instant its entry was
    written rather than now: a reading's instant is the session's evidence of life (#2722)."""
    if entry is None:
        return None
    at = instant_of(entry) if restated else utc()
    if at is None:
        return None
    version = entry.get("version")
    return read(entry, hook, at, version if isinstance(version, str) and version else "0.0.0")


def stated(source: str, facts: dict | None) -> dict | None:
    """A reading of a harness that publishes none of its own, in the record's own shape.

    None while what was read is not yet a whole one — a rollout whose opening record the poll
    has not reached names no session and no version. Anything else is handed on as it is, so a
    record that is wrong rather than incomplete is refused where every record is, with a reason.
    """
    if not facts:
        return None
    rec = {"v": V, "source": source, **facts}
    host = _hostname()
    if host:
        rec["hostname"] = host
    return rec if _REQUIRED <= set(rec) else None


def last_write(path: Path) -> float | None:
    """When the transcript at `path`, or a subagent's beside it, was last written, as a POSIX
    time: a forked skill or a foreground agent writes only its own file while the session waits on
    it (#5615). None when none can be read."""
    times = []
    for p in [path, *path.with_suffix("").joinpath("subagents").glob("*.jsonl")]:
        try:
            times.append(p.stat().st_mtime)
        except OSError:
            pass
    return max(times, default=None)


def active_at(mtime: float | None) -> str | None:
    """A reading's active_at for a write at `mtime`, to the minute, so a working session's reading
    changes once a minute rather than at every write."""
    if mtime is None:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:00Z", time.gmtime(mtime))


# A background task as Claude Code records it in the transcript (#5711): started, a tool result naming
# a shell's `backgroundTaskId`, or a subagent's `agentId` launched `async_launched` (#5736) or forked
# in the background; ended, the task-notification it queues, or the result of a TaskStop on it.
_NOTIFIED = re.compile(r"<task-notification>\s*<task-id>([^<]+)</task-id>")
# A subagent's id as its transcript's file name carries it.
_AGENT_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")
# By transcript: (inode, bytes read, the digest of every byte read, {task: started, Unix ms}, ended
# tasks, {teammate: spawned, Unix ms}, tool calls that hold the session's own stream). A transcript
# is appended to, so each read takes only what was written since; one that differs inside what was
# read of it is read again from the start. What was read is digested as it is taken, and the file is
# read against that before a read goes on (#13320): a Linux filesystem may give a deleted file's
# inode to the next file made, and a copy edited later on keeps the first bytes, so neither the
# inode nor a head of the file tells a replacement from the file read before.
_TASKS: dict[str, tuple[int, int, "hashlib._Hash", dict[str, int], set[str], dict[str, int], set[str]]] = {}
_TASKS_LOCK = threading.Lock()
_CHUNK = 1 << 20   # bytes read at a time of what a read checks the file against
_MARKS = (b'"backgroundTaskId"', b'"async_launched"', b'"forked"', b'"teammate_spawned"', b'"queue-operation"', b'"task_id"',
          b'"tool_use"')


def _digest(f, n: int) -> bytes | None:
    """The digest of the first `n` bytes of the file open as `f`, or None where it does not reach
    so far."""
    f.seek(0)
    h, left = hashlib.sha256(), n
    while left > 0:
        chunk = f.read(min(left, _CHUNK))
        if not chunk:
            return None
        h.update(chunk)
        left -= len(chunk)
    return h.digest()


def _is_hold(command: object) -> bool:
    """Whether a Bash call is the session holding its own stream open: the connect skill's recipe,
    run as a background shell where the plugin holds no stream. That shell is the session's reach,
    not its work (#6653), so the count of background tasks leaves it out. The launcher's `exec
    hold`, or the hold entry it resolves to, however the skill spells the path."""
    return isinstance(command, str) and (
        "steering-launch.py" in command and " exec hold" in command
        or "enroll/hold.py" in command)


def _tool_use(message: object) -> str | None:
    """The id of the tool call a user entry's result answers, where it names one: what ties a
    background task to the command that started it."""
    content = message.get("content") if isinstance(message, dict) else None
    for block in content if isinstance(content, list) else ():
        if isinstance(block, dict) and isinstance(block.get("tool_use_id"), str) and block["tool_use_id"]:
            return block["tool_use_id"]
    return None


def background(path: Path, since: int) -> int:
    """How many background tasks the transcript at `path` records starting at or after `since`, in
    Unix milliseconds, and not ending: the tasks of a process that started then and runs them still.
    A task an earlier process started died with it, whatever its transcript says. The session's own
    stream hold is not among them (#6653): it is how the session is reached, not work it is running.

    A named subagent is a teammate (#5797): spawned `teammate_spawned`, never notified, and its
    idle_notification is not its end, since it may still wait on its own shells. It counts while its
    own transcript, under the session's subagents, is mid-turn, and so do the tasks that records."""
    n, teammates = _scan(path, since)
    for agent in teammates:
        own = path.with_suffix("") / "subagents" / f"agent-{agent}.jsonl"
        try:
            m, _ = _scan(own, since)
        except FileNotFoundError:
            n += 1  # spawned, and nothing written yet
            continue
        n += m + (1 if _mid_turn(own) else 0)
    return n


def _scan(path: Path, since: int) -> tuple[int, list[str]]:
    """What was written to the transcript at `path` since its last read: its background tasks started
    at or after `since` and not ended, and the teammates it spawned then."""
    key = str(path)
    with _TASKS_LOCK, open(path, "rb") as f:
        st = os.fstat(f.fileno())
        state = _TASKS.get(key) or (st.st_ino, 0, hashlib.sha256(), {}, set(), {}, set())
        inode, offset, taken, launched, ended, teammates, holds = state
        if inode != st.st_ino or offset > st.st_size or taken.digest() != _digest(f, offset):
            inode, offset, taken = st.st_ino, 0, hashlib.sha256()
            launched, ended, teammates, holds = {}, set(), {}, set()
        f.seek(offset)
        blob = f.read()
        whole = blob[:blob.rfind(b"\n") + 1]   # a line being written is read when it is whole
        for line in whole.splitlines():
            if not any(k in line for k in _MARKS):
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            result = e.get("toolUseResult")
            if e.get("type") == "user" and isinstance(result, dict):
                at = _millis(e.get("timestamp"))
                agent, status = result.get("agentId"), result.get("status")
                task = result.get("backgroundTaskId") or (
                    agent if status == "async_launched" or status == "forked" and result.get("background") is True else None)
                if isinstance(task, str) and task and at is not None and _tool_use(e.get("message")) not in holds:
                    launched[task] = at
                elif status == "teammate_spawned" and isinstance(agent, str) and _AGENT_ID.fullmatch(agent) and at is not None:
                    teammates[agent] = at
                stopped = result.get("task_id")
                if isinstance(stopped, str) and str(result.get("message", "")).startswith("Successfully stopped task"):
                    ended.add(stopped)
            elif e.get("type") == "assistant" and isinstance(e.get("message"), dict):
                for block in e["message"].get("content") or ():
                    if not (isinstance(block, dict) and block.get("type") == "tool_use"):
                        continue
                    call, tool = block.get("id"), block.get("input")
                    if isinstance(call, str) and call and _is_hold(tool.get("command") if isinstance(tool, dict) else None):
                        holds.add(call)
            elif e.get("type") == "queue-operation" and e.get("operation") == "enqueue" and isinstance(e.get("content"), str):
                m = _NOTIFIED.match(e["content"])
                if m:
                    ended.add(m.group(1))
        taken = taken.copy()   # the digest kept is never the one a read leaves half-way
        taken.update(whole)
        offset += len(whole)
        _TASKS[key] = (inode, offset, taken, launched, ended, teammates, holds)
        return (sum(1 for task, at in launched.items() if at >= since and task not in ended),
                [agent for agent, at in teammates.items() if at >= since])


def _mid_turn(path: Path) -> bool:
    """Whether the transcript at `path` last left its agent working: its last message is not an
    assistant's that ended the turn."""
    try:
        text = tail(path)
    except OSError:
        return False
    for line in reversed(text.split("\n")):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict) or e.get("type") not in ("user", "assistant"):
            continue
        message = e.get("message")
        return e["type"] == "user" or not (isinstance(message, dict) and message.get("stop_reason") == "end_turn")
    return False


def _millis(ts: object) -> int | None:
    """A transcript entry's timestamp in Unix milliseconds, or None."""
    if not isinstance(ts, str):
        return None
    try:
        return int(datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def instant_of(entry: dict) -> str | None:
    """The instant a transcript entry was written, to the second, or None when it names none."""
    ts = entry.get("timestamp")
    at = ts[:19] + "Z" if isinstance(ts, str) else None
    return at if is_instant(at) else None
