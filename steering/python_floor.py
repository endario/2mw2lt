"""The Python the plugin's scripts need, refused in words a person can act on.

An entrypoint that can reach code needing a newer Python calls `require()` before importing
anything else, and a script a harness's hook runs calls `hook()` the same way — saying whether its
event reads an exit 2 as blocking — so a stock macOS `python3` (3.9) is left for a newer one the
machine has, and where there is none, or one's `ssl` cannot load, a sentence is said rather than a
traceback; one that cannot reach it does not call it
(python_floor_test.py). It must itself parse and run on the oldest Python a person may have.
"""
from __future__ import annotations

import sys
import time

# steering/pyproject.toml's requires-python: the version a machine installs for this repository
# (the owner's ruling, 2026-11-16 — no backward compatibility with an older one).
NEEDS = (3, 12)

# The variable the agent exports to every session it launches, naming its bundled interpreter
# (#10540): the command forms resolve `${STEERING_PYTHON:-python3}`, and this module resolves the
# same interpreter so what the forms run is what is checked. A variable survives the login shells
# macOS path_helper reorders; a PATH prepend does not.
ENV = "STEERING_PYTHON"

# The carried start: the first Python of a hook's launch stamps the wall clock into this variable, so a re-exec
# through STEERING_PYTHON (reexec() below) keeps counting from the earliest start rather than beginning again.
STARTED_ENV = "STEERING_HOOK_STARTED"
TRUST_AGE = 120.0   # a stamp older than this is some earlier process's, never this hook's


def _proc(pid: int):
    """(seconds since process `pid` began, its name) from the operating system, or None where it cannot say."""
    try:
        import os
        if sys.platform.startswith("linux"):
            with open(f"/proc/{pid}/stat", "rb") as f:
                stat = f.read().decode("utf-8", "replace")
            name = stat.partition("(")[2].rpartition(")")[0]
            ticks = int(stat.rpartition(")")[2].split()[19])
            with open("/proc/uptime", "rb") as f:
                uptime = float(f.read().split()[0])
            return uptime - ticks / os.sysconf("SC_CLK_TCK"), name
        if sys.platform == "darwin":
            import ctypes
            import ctypes.util
            import struct
            libc = ctypes.CDLL(ctypes.util.find_library("c"))
            mib = (ctypes.c_int * 4)(1, 14, 1, pid)   # CTL_KERN, KERN_PROC, KERN_PROC_PID
            size = ctypes.c_size_t(0)
            if libc.sysctl(mib, 4, None, ctypes.byref(size), None, 0) != 0 or size.value < 300:
                return None
            buf = ctypes.create_string_buffer(size.value)
            if libc.sysctl(mib, 4, buf, ctypes.byref(size), None, 0) != 0:
                return None
            seconds, micro = struct.unpack_from("@qi", buf.raw, 0)   # kp_proc.p_starttime, a struct timeval
            name = buf.raw[243:260].split(b"\0")[0].decode("utf-8", "replace")   # kp_proc.p_comm
            return time.time() - (seconds + micro / 1e6), name
    except Exception:
        return None
    return None


def _own_age() -> float:
    """Seconds since this process began, from the operating system, or 0.0 where it cannot say."""
    found = _proc(__import__("os").getpid())
    return found[0] if found else 0.0


SHELLS = ("sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh")
# A shell that began longer ago than this is not the one the harness ran this hook's command in: the guards' hooks
# are registered with five seconds.
LAUNCH_SHELL_AGE = 5.0


def _launch_age() -> float:
    """How long the shell this hook's command ran in has been running, when the parent is one and began within the
    hook's own timeout: the earliest instant of the hook's launch this process can see."""
    import os
    found = _proc(os.getppid())
    if found and found[1].lstrip("-") in SHELLS and 0.0 <= found[0] <= LAUNCH_SHELL_AGE:
        return found[0]
    return 0.0


def _age() -> float:
    """How long this hook has been running: the latest start-back of the carried stamp, this process's own age and the
    launching shell's."""
    import os
    age = max(_own_age(), _launch_age())
    stamp = os.environ.pop(STARTED_ENV, "")   # taken: a hook's own children never inherit it as theirs
    try:
        carried = time.time() - float(stamp)
        if 0.0 <= carried <= TRUST_AGE:
            age = max(age, carried)
    except ValueError:
        pass
    return min(max(age, 0.0), TRUST_AGE)


# This hook's start as early as the script can say it, counted back over the process's own age, the start of the shell
# that launched it (when that began within the hook's own timeout) and any re-exec: the guards' budgets run from
# here, so the shell, interpreter boot, a re-exec and their own imports are inside the registered timeout, not
# beside it. What it cannot see is the harness's own wait before it forked that shell: no hook command here
# carries a launch stamp, and HOOK_MARGIN_SECONDS is what the guards leave for that.
STARTED = time.monotonic() - _age()

# Set by `hook()`: this process is a harness's hook, which its harness kills at the timeout it registered. A
# read that waits as long as a loaded host needs outside a hook keeps to a shorter wait inside one (door.py).
IN_HOOK = False


def _sentence(found: tuple) -> str:
    return (f"2mw2lt needs Python {NEEDS[0]}.{NEEDS[1]} or later; this is {found[0]}.{found[1]}. "
            "Install a newer one (Homebrew has one for macOS) and run it again.")


AGENT = "~/.local/share/2mw2lt-agent"   # where the agent installs itself, its Python among it


def agent_here() -> bool:
    """Whether this login has the 2mw2lt agent, or runs in a session one launched. An uninstall that kept
    something leaves the directory, with a marker in it."""
    import os
    root = os.path.expanduser(AGENT)
    return bool(os.environ.get(ENV)) or os.path.isdir(root) and not os.path.exists(os.path.join(root, "uninstalled"))


def _uv_pythons() -> str:
    """Where uv keeps the Pythons it installs, which its own variables can move."""
    import os
    return (os.environ.get("UV_PYTHON_INSTALL_DIR")
            or os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "uv", "python"))


def installed() -> str | None:
    """The interpreter a script can re-run under: the newest the agent holds, else the newest uv installed,
    which is there before the first agent is (#15788), or None. It is taken as
    `STEERING_PYTHON` is, unasked: asking costs seconds a hook may not have, and install and connect
    ask it (`on_path`). No name on PATH is searched for: a stale shim can exit 0, passing a guard's
    call unread."""
    import glob
    import os
    for root in (os.path.join(os.path.expanduser(AGENT), "python"), _uv_pythons()):
        found = []
        for exe in glob.glob(os.path.join(glob.escape(root), "cpython-*", "bin", "python3")):
            parts = exe.split("/cpython-")[-1].split("-")[0].split(".")
            if all(p.isdigit() for p in parts) and tuple(map(int, parts)) >= NEEDS and os.path.isfile(exe) and os.access(exe, os.X_OK):
                found.append((tuple(map(int, parts)), exe))
        if found:
            return max(found)[1]
    return None


def reexec() -> None:
    """Re-run the calling script, when this interpreter is under the floor, under the one
    `STEERING_PYTHON` names, or where it names none, the agent's own or uv's (`installed`). That is what lets a bare `python3` command form still work on a machine whose
    PATH python3 is macOS's 3.9 (#10540): the agent's export survives the login shell the PATH
    reorder happens in. A form that is not a file on argv — `-c`, `-m`, a REPL — is left to the
    refusal, and a variable that names this same interpreter or nothing executable is treated as
    absent, which ends the chain at this refusal rather than looping it: a variable that names one
    is never overridden by a search."""
    import os
    if tuple(sys.version_info[:2]) >= NEEDS:
        return
    target = os.environ.get(ENV) or installed()
    if not target or not os.access(target, os.X_OK):
        return
    if not sys.argv or sys.argv[0] in ("", "-c", "-m"):
        return
    try:
        if os.path.realpath(target) == os.path.realpath(sys.executable or ""):
            return
        # The new interpreter counts from this hook's first start, not from its own.
        os.environ[STARTED_ENV] = repr(time.time() - (time.monotonic() - STARTED))
        os.execv(target, [target] + sys.argv)
    except OSError:
        return


def require(found=None) -> None:
    found = tuple((found or sys.version_info)[:2])
    if found < NEEDS:
        if found == tuple(sys.version_info[:2]):
            reexec()
        sys.exit(_sentence(found))
    try:
        import ssl  # noqa: F401
    except ImportError as e:
        # Seen 2026-10-17: a Homebrew Python whose OpenSSL belongs to another login on the Mac.
        sys.exit(f"2mw2lt needs a Python that can speak HTTPS; {sys.executable} cannot load `ssl` ({e}). "
                 "Use another, such as one uv installs, and run it again.")


def hook(*, blocking: bool, found=None) -> None:
    """`require()` for a script a harness's hook runs. `blocking` is the call site's word for
    what its own event does with an exit 2 — never inferred, since the refusal fires before the
    payload that would name the event is read. A PreToolUse guard says True: there 2 refuses the
    tool call, which is the point (#9888). Every other event says False, because a 2 means
    something else on it — PermissionRequest denies the ask, Stop loops the turn,
    UserPromptSubmit erases the prompt — so the refusal goes to stderr and exits 0, which the
    harness notes and proceeds past. So does a guard's where no agent is installed (#15788): every command of
    every repository would be refused, the install that brings a Python among them, and the guards stop a
    reflex rather than hold a line. A crash or a bare non-zero is only ever noted — how the
    trap guard died on every Bash call on a 3.9 Mac and was never missed."""
    global IN_HOOK
    IN_HOOK = True
    try:
        require(found)
    except SystemExit as e:
        if blocking and not agent_here():
            print(f"{e.code} Until then 2mw2lt does not check this tool call.", file=sys.stderr)
            sys.exit(0)
        print(e.code, file=sys.stderr)
        sys.exit(2 if blocking else 0)


def on_path() -> tuple[tuple[int, ...] | None, str]:
    """The interpreter a hook's script ends up under — `STEERING_PYTHON` where the environment names
    one, else the `python3` PATH resolves (#10540), or where that is under the floor the one the
    script re-runs itself under: (its version, its path), or (None, why it could not be asked).
    Install and connect check this interpreter rather than the one running them (#9888)."""
    import os
    import shutil
    named = os.environ.get(ENV)
    exe = named or shutil.which("python3")
    answer = _version(exe) if exe else (None, f"{ENV} names no interpreter and PATH names no python3")
    # Only a python3 that runs and is old reaches the re-run: with none, or a broken one, a hook never starts.
    if not named and answer[0] is not None and answer[0][:2] < NEEDS:
        if other := installed():
            return _version(other, imports="sys, ssl")
    return answer


def _version(exe: str, imports: str = "sys") -> tuple[tuple[int, ...] | None, str]:
    import subprocess
    try:
        run = subprocess.run([exe, "-c", f"import {imports}; print('%d.%d.%d' % sys.version_info[:3])"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"{exe} would not say its version ({e})"
    if run.returncode != 0:
        said = run.stderr.strip().splitlines()
        return None, f"{exe} exited {run.returncode} when asked its version" + (f": {said[-1][:200]}" if said else "")
    try:
        return tuple(int(part) for part in run.stdout.strip().split(".")), exe
    except ValueError:
        return None, f"{exe} answered {run.stdout.strip()[:80]!r}, not a version"


def path_why(found: tuple | None, exe: str, again: str) -> str:
    need = f"{NEEDS[0]}.{NEEDS[1]}"
    form = f"`${{{ENV}:-python3}}`"
    if found is None:
        return (f"2mw2lt's hooks run {form}, and {exe}; install Python {need} or later "
                f"(Homebrew has one for macOS), then {again}.")
    return (f"2mw2lt's hooks run {form}, which here resolves to {exe} at "
            f"{'.'.join(str(v) for v in found)}, and the workspace needs Python {need} or later. "
            f"Install a newer one (Homebrew has one for macOS), then {again}.")


def on_path_refusal(again: str = "run this again") -> str | None:
    """Why the interpreter the hooks will run is refused — the version found, the one needed and
    the fix — or None when it meets the floor."""
    found, exe = on_path()
    if found is None or tuple(found[:2]) < NEEDS:
        return path_why(found, exe, again)
    return None
