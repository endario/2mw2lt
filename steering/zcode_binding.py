"""A zcode session's binding names the process to serve (#6257).

A zcode session cannot name itself: no variable it exports reaches the processes it runs
(measured, 2026-10-13-zcode-seated-glue-design.md — the session id reaches hooks and stops there), and no
MCP template carries one. What the session does have is a process: every hook, every tool child
and the plugin's MCP server hang off the same zcode process, so a binding keyed by that pid —
published by the hooks, which know the session id, resolved by walking the reader's own
ancestor chain — names the session without a guess and without trusting a cwd that two
sessions can share.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import atomic_file  # noqa: E402  # steering/ is on the path of every importer
import bearer_file  # noqa: E402
import runtime_id  # noqa: E402
from local_workspace import errno_name, local_read  # noqa: E402

# The claim cadence (holder.FRESH_S): a binding older than this names a process whose session
# had no hook fire for that long — gone, or close enough that guessing by it is wrong.
BINDING_FRESH = 180
_SAFE_PID = re.compile(r"^[0-9]+$")


class Refused(Exception):
    """Why no binding was resolved. The caller reports it; nothing is guessed. `reason` says which
    check refused in fixed words, never a value read from a binding or the environment, so it may
    be kept where the message may not."""

    def __init__(self, message: str, reason: str = ""):
        super().__init__(message)
        self.reason = reason


def binding_path(ws: Path, pid) -> Path:
    """The binding file for a zcode process, beside the holder claims — one holder location."""
    if not isinstance(pid, int) or not _SAFE_PID.match(str(pid)):
        raise ValueError(f"unsafe pid: {pid!r}")
    return ws / ".claude" / "steering-holders" / f"{pid}.binding.json"


def enrol_failed_path(ws: Path, pid) -> Path:
    """Where a sandboxed launch's hook leaves why its session was not enrolled, beside its binding, for
    the launch's start to read when the hook could not tell the agent (zcode.EnrolFailedPath)."""
    return binding_path(ws, pid).with_name(f"{pid}.enrol-failed")


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_file.write_atomic(path, json.dumps(payload), 0o600)


def publish(ws: Path, psession: str, cwd: str, pid: int | None = None, at: float | None = None,
            reap_at: float | None = None, chain=None, proof: dict | None = None,
            workspace: str | None = None, budget=None) -> Path:
    """Write this session's binding, reaping what has gone stale.

    `pid` is the zcode process; the default finds it by walking this process's ancestors — the
    publisher is a hook, a direct child of the session it serves. The reaper keeps the directory
    to live bindings: a stale file is a session that is gone, and leaving it would have the next
    pid the kernel reuses resolve to it. A restricted SessionStart passes `proof` to replace its
    model/source/proof_at; later events pass None and preserve those fields while refreshing `at`.

    `workspace` is the workspace the hook resolved `cwd` into, as `workspace_root` names it:
    `STEERING_WORKSPACE` where the hook's environment sets it, a placed clone's served root, else
    the parent of the git common directory (#12207). `cwd` is wherever the session's shell stands,
    a worktree of the workspace among them, and once git removes that directory no reader can ask
    what it belonged to, so the workspace is recorded beside it and outlives the directory. None
    records none, and a reader judges the binding by `cwd` alone.
    """
    pid = pid if pid is not None else _zcode_pid(chain, budget=budget)
    path = binding_path(ws, pid)
    now = at if at is not None else time.time()
    record = {"psession": psession, "cwd": str(cwd), "pid": pid, "at": now}
    # The birth names the process where `at` cannot: a stepped clock moves one against the other (#15532).
    # A Linux cage numbers its processes apart from the machine, so there a sandboxed launch's hook would
    # read another process's birth, or none, for the pid the machine's readers know: it records none.
    apart = bearer_file.launched() and sys.platform != "darwin"
    if (since := None if apart else runtime_id.born(pid)) is not None:
        record["since"] = since
    if workspace is not None:
        record["workspace"] = str(workspace)
    if proof is None:
        try:
            prior = json.loads(path.read_text())
        except (OSError, ValueError, AttributeError):
            prior = {}
        if not isinstance(prior, dict):
            prior = {}
        for key in ("model", "source", "proof_at"):
            if key in prior:
                record[key] = prior[key]
    else:
        for key in ("model", "source"):
            value = proof.get(key)
            if isinstance(value, str) and value.strip():
                record[key] = value.strip()
        proof_at = proof.get("proof_at")
        record["proof_at"] = proof_at if isinstance(proof_at, (int, float)) and not isinstance(proof_at, bool) else now
    _write(path, record)
    # The binding stands once written: reaping is housekeeping the next hook repeats, so its failure
    # never reads as a publication that failed — a SessionStart's proof among it.
    try:
        reap(path, (reap_at if reap_at is not None else now) - BINDING_FRESH)
    except Exception:
        pass
    return path


def reap(path: Path, cutoff: float) -> None:
    """Removes every binding beside path that is unreadable, or whose payload's `at` is older than
    cutoff and whose process is gone. A quiet session fires no hook for hours, and its agent reads
    its binding to refuse its conversation to another launch."""
    for old in path.parent.glob("*.binding.json"):
        if old == path:
            continue
        try:
            at = json.loads(old.read_text()).get("at")
        except (OSError, ValueError, AttributeError):
            at = None
        # the payload's `at` is the truth, not the file's mtime: a binding is written when its
        # hook fires, and an unreadable one serves nobody.
        if not isinstance(at, (int, float)) or (at < cutoff and not _alive(old.name.split(".", 1)[0])):
            try:
                old.unlink()
            except OSError:
                pass
    # A launch's hook leaves why it was not enrolled for its start (hook_glue.launch_failed), which may
    # read it after the process has gone: it is kept past the process for as long as a binding is.
    for note in path.parent.glob("*.enrol-failed"):
        try:
            stale = note.stat().st_mtime < cutoff
        except OSError:
            continue
        if stale and not _alive(note.name.split(".", 1)[0]):
            try:
                note.unlink()
            except OSError:
                pass


def _alive(pid: str) -> bool:
    """Whether pid names a process that has not exited. Signalling none, it asks the kernel alone, which
    a cage answers too: a process outside it is refused (EPERM), not unknown (ESRCH)."""
    if not _SAFE_PID.match(pid):
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def resolve(ws: Path, cwd: str | None = None, at: float | None = None, entry: str | None = None,
            chain=None, budget=None) -> dict:
    """The binding of the zcode process this process hangs off, or `Refused` saying why.

    Fresh and naming this reader's own workspace: the pair bounds pid reuse to a window in
    which the reused pid must also name the same workspace, and it keeps two sessions in one
    workspace from answering for each other. A binding is judged by the workspace its hook
    recorded, and by the directory it ran in where none is recorded, as Go's reader judges it.
    `entry` is the zcode entry path to match in an ancestor's cmdline (the `ZCODE_APP_CLI_ENTRY`
    the runtime exports to hooks and the plugin's server); `chain` is the ancestor walk,
    injectable for tests. `budget` is a hook's deadline for the `ps` reads of the walk.
    """
    pid = _zcode_pid(chain, entry, budget)
    path = binding_path(ws, pid)
    try:
        binding = json.loads(path.read_text())
    except (OSError, ValueError) as why:
        raise Refused(f"the binding for zcode pid {pid} is unreadable; run the session's hooks "
                      f"(a SessionStart publishes it)",
                      f"its binding could not be read ({errno_name(why)})" if isinstance(why, OSError)
                      else "its binding is malformed") from None
    if not isinstance(binding, dict) or not isinstance(binding.get("psession"), str):
        raise Refused(f"the binding for zcode pid {pid} is unreadable; run the session's hooks",
                      "its binding is malformed")
    named = binding.get("workspace") or binding.get("cwd")
    mine = os.path.realpath(str(ws))
    reader = os.path.realpath(str(cwd if cwd is not None else os.getcwd()))
    if not isinstance(named, str) or _workspace(named, budget) != mine:
        raise Refused(f"the binding for zcode pid {pid} names another workspace ({named!r}, "
                      f"this reader serves {mine!r}); a reused pid, or another session's file",
                      "its binding names another workspace")
    then = binding.get("at")
    if not isinstance(then, (int, float)) or isinstance(then, bool):
        raise Refused(f"the binding for zcode pid {pid} names no time it was published; run the session's hooks",
                      "its binding's time is malformed")
    if (at if at is not None else time.time()) - then > BINDING_FRESH:
        raise Refused(f"the binding for zcode pid {pid} is stale; its session had no hook fire "
                      f"for over {BINDING_FRESH} s", "its binding is stale")
    return binding


def _workspace(path: str, budget=None) -> str:
    """The workspace `path` belongs to, as Go's binding reader compares it; the path itself where
    no git lookup answers, which keeps the seam's fixtures and a malformed binding honest. A lookup that
    waited and missed is not an answer: it raises, so a busy machine never reads as another workspace."""
    from local_workspace import LOCAL_READ_SECONDS, LocalReadTimeout, common_root, placed_served
    try:
        timeout = LOCAL_READ_SECONDS if budget is None else budget.left(f"the workspace lookup from {path}")
        root = common_root(Path(path), timeout=timeout)
        return os.path.realpath(str(placed_served(root) or root))
    except LocalReadTimeout:
        raise
    except (OSError, subprocess.SubprocessError, ValueError):
        return os.path.realpath(path)


def _zcode_pid(chain=None, entry: str | None = None, budget=None) -> int:
    """The zcode process at the root of this process's ancestor chain.

    The walk is what the host offers — `/proc` on Linux, `ps` on macOS — behind one seam so the
    tests drive a fake chain. An ancestor's cmdline names the zcode entry (`entry`, or the
    `ZCODE_APP_CLI_ENTRY` the runtime exports); the first such ancestor from this process
    upward is the session's own zcode process.
    """
    if chain is None and bearer_file.launched():
        # A sandboxed launch's cage runs no ps: its agent says which process it placed.
        from local_workspace import launch_process
        try:
            pid = launch_process().get("pid")
        except OSError as why:
            raise Refused(f"this sandboxed launch's zcode process is unknown: {why}",
                          "this sandboxed launch's placement could not be read: "
                          + (getattr(why, "reason", "") or errno_name(why))) from None
        if not isinstance(pid, int) or pid <= 1:
            raise Refused("this sandboxed launch's agent names no process its start placed",
                          "this sandboxed launch's agent names no process its start placed")
        return pid
    want = entry or os.environ.get("ZCODE_APP_CLI_ENTRY")
    for pid, cmdline in (chain() if chain is not None else _walk(budget)):
        # The runtime retitles itself `zcode-cli`, and it is the parent of every hook, the
        # plugin's MCP server and every tool child; its launcher's cmdline names the entry by the
        # symlink it was started through, never the real path the env carries (measured live,
        # M4 2026-10-14), so the title is what is matched first.
        argv0 = cmdline.split()[0] if cmdline.split() else ""
        if os.path.basename(argv0) == "zcode-cli" or (want is not None and want in cmdline):
            return pid
    raise Refused("no zcode process in this process's ancestry; a zcode session's hook, server "
                  "or tool child resolves, nothing else does", "no zcode process is in this process's ancestry")


def _walk(budget=None):
    """(pid, cmdline) from this process to init, on the host's own primitives. Each `ps` read is held to the
    hook's `budget` where there is one, else to the wait sized for a loaded host."""
    if sys.platform == "darwin":
        pid = os.getpid()
        while pid > 1:
            # A miss raises `LocalReadTimeout` to the zcode tool's caller, which reports the binding unresolved.
            args, read = ["ps", "-o", "ppid=,command=", "-p", str(pid)], f"the ps read of process {pid}"
            asked = (budget.run(args, read, capture_output=True, text=True) if budget is not None
                     else local_read(args, read, capture_output=True, text=True))
            line = asked.stdout.strip()
            if not line:
                return
            ppid_s, _, command = line.partition(" ")
            yield pid, command
            try:
                pid = int(ppid_s)
            except ValueError:
                return
        return
    pid = os.getpid()
    while pid > 1:
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmdline = f.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
            with open(f"/proc/{pid}/stat", "rb") as f:
                stat = f.read().decode("utf-8", "replace")
        except OSError:
            return
        yield pid, cmdline
        # the ppid is the field after the parenthesised comm, itself the first close paren
        tail = stat.rpartition(")")[2].split()
        try:
            pid = int(tail[1])
        except (IndexError, ValueError):
            return
