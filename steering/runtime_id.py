from __future__ import annotations

import ctypes
import ctypes.util
import hashlib
import io
import json
import math
import os
import time
import re
import secrets
import subprocess
import sys
from pathlib import Path

import atomic_file
import bearer_file
from local_workspace import process_argv, process_env as process_env

TYPE_CHECKING = False  # a type checker reads it as true; typing's own would load typing in every hook
if TYPE_CHECKING:
    import datetime

NODE_FILE = Path(os.environ.get("STEERING_NODE_FILE", str(Path.home() / ".steering" / "node-id")))


def valid_node(v: str) -> bool:
    return len(v) == 32 and all(c in "0123456789abcdef" for c in v)


def node_id(node_file: Path | None = None) -> str | None:
    """A 128-bit id minted on first use, or None when the machine's canonical value cannot be
    read or is not one — never a malformed id, never an exception."""
    node_file = node_file or NODE_FILE
    try:
        v = node_file.read_text().strip()
        if valid_node(v):
            return v
        if v or node_file.exists():
            return None  # a canonical file with the wrong contents is an operator's problem, not a new id
    except OSError:
        pass
    try:
        node_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            atomic_file.write_atomic(node_file, secrets.token_hex(16), mode=0o600, overwrite=False)
        except FileExistsError:
            pass
        v = node_file.read_text().strip()
        return v if valid_node(v) else None
    except OSError:
        return None


# The bound for a caller with no hook deadline over it, connect and the witness: on a loaded host
# `ps` is slow rather than absent, and a None here refuses a session that is there. The hooks keep
# their own bounds.
PS_PATIENT = 5.0


def process_start(pid: int, timeout: float = 1.0) -> str | None:
    """`pid`'s start as `ps` prints it, counted from the boot instant the agent kept for this boot where
    it kept one: `ps` counts from the kernel's, which a stepped clock moves (#15532). So where one is kept
    and `/proc` does not answer, the start is unreadable, never `ps`'s."""
    kept, zone = _kept_boot(), _kept_zone()
    if kept is not None:
        sec = _proc_start(pid, kept)
    elif zone is None:
        return _clock_start(pid, timeout)
    else:
        b = birth(pid)
        sec = b[0] if b else _proc_start(pid)
        if sec is None:
            sec = _ps_epoch(pid, timeout)
    return _printed(sec, zone) if sec is not None else None


def _printed(sec: int, zone: datetime.tzinfo | None = None) -> str:
    """sec as `ps` prints an lstart in the C locale, whatever locale this process has set: in `zone`, or in
    this process's own."""
    if zone is None:
        t = time.localtime(sec)
    else:
        import datetime  # only where a zone is kept, as zoneinfo is in _kept_zone
        t = datetime.datetime.fromtimestamp(sec, zone).timetuple()
    day = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[t.tm_wday]
    month = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")[t.tm_mon - 1]
    return f"{day} {month} {t.tm_mday:2d} {t.tm_hour:02d}:{t.tm_min:02d}:{t.tm_sec:02d} {t.tm_year}"


def _kept_zone() -> datetime.tzinfo | None:
    """The zone the agent kept beside the node id (Go's `proc.KeepZone`), which a start is printed in, or None
    where it kept none. Read here and never written, as `_kept_boot` is."""
    try:
        raw = (Path(os.path.realpath(NODE_FILE)).parent / "zone").read_bytes()
    except OSError:
        return None
    # One that ends before its footer's last line break is torn, and version 1 has no footer to tell.
    if raw[4:5] < b"2" or not raw.endswith(b"\n"):
        return None
    import zoneinfo  # only where a zone is kept: a hook pays for each import
    try:
        return zoneinfo.ZoneInfo.from_file(io.BytesIO(raw))
    except Exception:  # what a file that is no zone raises is not one kind
        return None


def _ps_epoch(pid: int, timeout: float) -> int | None:
    """`pid`'s start in whole Unix seconds by `ps`, asked in UTC: it opens no zone file outside the system's."""
    import calendar  # only where a zone is kept and the kernel gives no birth
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=timeout,
                             env={**os.environ, "LC_ALL": "C", "TZ": "UTC0"}).stdout.split()
        month = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split().index(out[1]) + 1
        return calendar.timegm(time.strptime(f"{month} {' '.join(out[2:])}", "%m %d %H:%M:%S %Y"))
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError):
        return None


def _clock_start(pid: int, timeout: float = 1.0) -> str | None:
    """`pid`'s start on the clock as it stands."""
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=timeout,
                             env={**os.environ, "LC_ALL": "C"}).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        out = ""
    # `ps` is setuid, and a sandboxed process may not exec it: a confined brain's observe hook
    # could name no runtime (doc 94 §3). The kernel's birth instant, in `ps`'s own `lstart`
    # format, is the same string for a process of this user, so the id derived from it is too.
    return out or _lstart(pid)


def _lstart(pid: int) -> str | None:
    b = birth(pid)
    sec = b[0] if b else _proc_start(pid)
    return _printed(sec) if sec is not None else None


BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
BOOT_STAT = Path("/proc/stat")
_BOOT_ID_SHAPE = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def _kept_boot() -> int | None:
    """The boot instant the agent kept for this boot beside the node id (Go's `proc.KeepBoot`), or None
    where it kept none. Read here and never written: a plugin newer than its agent must go on reading
    births as that agent does."""
    try:
        boot = BOOT_ID.read_text().strip()
        if not _BOOT_ID_SHAPE.fullmatch(boot):
            return None
        kept = int((Path(os.path.realpath(NODE_FILE)).parent / f"boot-{boot}").read_text())
    except (OSError, ValueError):
        return None
    return kept if kept > 0 else None


def _proc_stat(pid: int) -> list[str] | None:
    """The fields of `/proc/<pid>/stat` after the command name, so the parent is [1] and the start in
    ticks since boot [19]; None where there is no such process or no `/proc`."""
    try:
        # The command name, field 2, may hold spaces and parentheses; the fields after it do not.
        fields = Path(f"/proc/{int(pid)}/stat").read_text(errors="replace").rpartition(")")[2].split()
    except (OSError, ValueError):
        return None
    return fields if len(fields) > 19 else None


def _proc_start(pid: int, boot: int | None = None) -> int | None:
    """`pid`'s start in whole Unix seconds: the ticks since boot, from `boot`, or from `/proc/stat`'s
    btime as Linux's `ps` computes it, for where `ps` does not answer in its bound."""
    ticks = boot_ticks(pid)
    if ticks is None:
        return None
    boot = _clock_boot() if boot is None else boot
    return None if boot is None else boot + int(ticks) // os.sysconf("SC_CLK_TCK")


def _clock_boot() -> int | None:
    """The boot instant on the clock as it stands, which a step moves."""
    try:
        return int(next(line.split()[1] for line in BOOT_STAT.read_text().splitlines() if line.startswith("btime ")))
    except (OSError, ValueError, IndexError, StopIteration):
        return None


_PROC_PIDTBSDINFO = 3


class _ProcBsdInfo(ctypes.Structure):
    _fields_ = [("pbi_flags", ctypes.c_uint32), ("pbi_status", ctypes.c_uint32), ("pbi_xstatus", ctypes.c_uint32),
                ("pbi_pid", ctypes.c_uint32), ("pbi_ppid", ctypes.c_uint32), ("pbi_uid", ctypes.c_uint32),
                ("pbi_gid", ctypes.c_uint32), ("pbi_ruid", ctypes.c_uint32), ("pbi_rgid", ctypes.c_uint32),
                ("pbi_svuid", ctypes.c_uint32), ("pbi_svgid", ctypes.c_uint32), ("rfu_1", ctypes.c_uint32),
                ("pbi_comm", ctypes.c_char * 16), ("pbi_name", ctypes.c_char * 32), ("pbi_nfiles", ctypes.c_uint32),
                ("pbi_pgid", ctypes.c_uint32), ("pbi_pjobc", ctypes.c_uint32), ("e_tdev", ctypes.c_uint32),
                ("e_tpgid", ctypes.c_uint32), ("pbi_nice", ctypes.c_int32),
                ("pbi_start_tvsec", ctypes.c_uint64), ("pbi_start_tvusec", ctypes.c_uint64)]


def _libproc() -> ctypes.CDLL:
    """macOS's libproc, never looked for elsewhere: on Linux `find_library` runs a toolchain to find
    nothing (#13512)."""
    if sys.platform != "darwin":
        raise OSError("no libproc off macOS")
    return ctypes.CDLL(ctypes.util.find_library("proc"))


def birth(pid: int) -> tuple[int, int] | None:
    """The kernel's birth instant of `pid` as (sec, usec) from one proc_pidinfo call, or None
    when there is no such process or the platform has no libproc."""
    try:
        lib = _libproc()
        info = _ProcBsdInfo()
        n = lib.proc_pidinfo(int(pid), _PROC_PIDTBSDINFO, 0, ctypes.byref(info), ctypes.sizeof(info))
    except Exception:
        return None
    if n != ctypes.sizeof(info) or info.pbi_pid != int(pid):
        return None
    return int(info.pbi_start_tvsec), int(info.pbi_start_tvusec)


def _ppid(pid: int, timeout: float = 1.0) -> int | None:
    try:
        out = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True,
                             timeout=timeout, env={**os.environ, "LC_ALL": "C"}).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return int(out) if out.isdigit() else None


def parent_of(pid: int) -> int | None:
    """The parent of `pid`, or None when there is no such process. Unforgeable by the child:
    only the kernel sets it, and only a fork by the parent itself produces it.

    `/proc` answers where it is, with no `ps` whose bound a loaded host outruns, which ended the
    ancestry walk short (#13514); `birth`'s call carries it where libproc is, and `ps` answers
    where neither does.
    """
    fields = _proc_stat(pid)
    if fields:
        return int(fields[1])
    try:
        lib = _libproc()
        info = _ProcBsdInfo()
        n = lib.proc_pidinfo(int(pid), _PROC_PIDTBSDINFO, 0, ctypes.byref(info), ctypes.sizeof(info))
    except Exception:
        return _ppid(pid)
    if n != ctypes.sizeof(info) or info.pbi_pid != int(pid):
        return _ppid(pid)
    return int(info.pbi_ppid)


def started_at(pid: int) -> str | None:
    """When `pid` started, or None when there is no such process — the fact a reused pid does
    not carry, and the one this system already keys process identity on.

    `birth` is one native call and answers where libproc does; `ps` answers where it does not.
    Preferring one and falling back keeps a machine on one of the two, so a sighting and the
    check that re-validates it are not read in different units.
    """
    b = birth(pid)
    return f"{b[0]}.{b[1]:06d}" if b is not None else process_start(pid)


def born(pid: int) -> str | None:
    """`pid`'s birth as Go's `proc.StartedAt` writes it where the kernel answers, `sec.usec`, for a record
    either language reads: the kernel's on a Mac, and on Linux its ticks over the boot instant a start is
    counted from. It asks no `ps`, whose string Go writes where the kernel does not answer, as
    `started_at` gives it; None there, and where there is no such process."""
    b = birth(pid)
    if b is not None:
        return f"{b[0]}.{b[1]:06d}"
    ticks, boot = boot_ticks(pid), _kept_boot() or _clock_boot()
    if ticks is None or boot is None:
        return None
    sec, left = divmod(int(ticks), os.sysconf("SC_CLK_TCK"))
    return f"{boot + sec}.{left * 1_000_000 // os.sysconf('SC_CLK_TCK'):06d}"


_NATIVE_BIRTH = re.compile(r"([0-9]+)\.([0-9]{6})")


def same_birth(one: str, other: str) -> bool:
    """Whether two recorded births are one, as Go's `proc.SameBirth` compares them: exactly, or one the
    kernel's `sec.usec` and the other its whole second as `ps` prints it."""
    def printed(birth: str) -> str | None:
        native = _NATIVE_BIRTH.fullmatch(birth)
        try:
            return _printed(int(native[1]), _kept_zone()) if native else None
        except (OverflowError, ValueError, OSError):
            return None  # no instant a clock can show
    return one == other or printed(one) == other or printed(other) == one


def boot_ticks(pid: int) -> str | None:
    """`pid`'s start in clock ticks since boot, field 22 of `/proc/<pid>/stat`: the form Claude Code's
    session registry records `procStart` in on Linux, where macOS records `ps`'s `lstart` in UTC.
    None where there is no such process or no `/proc`."""
    fields = _proc_stat(pid)
    return fields[19] if fields and fields[19].isdigit() else None


def started_epoch(pid: int) -> float | None:
    """Unix start seconds on the clock as it stands, which a file's time is held against, converted
    locally where only ps's lstart is available. No identity: a stepped clock moves it."""
    b = birth(pid)
    if b is not None:
        return b[0] + b[1] / 1_000_000
    start = _clock_start(pid)
    if not start:
        return None
    try:
        weekday, month, day, clock, year = start.split()
        if weekday not in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"):
            return None
        # ps forces C locale; numeric parsing does not depend on this process's LC_TIME.
        month_number = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split().index(month) + 1
        local = time.strptime(f"{month_number} {day} {clock} {year}", "%m %d %H:%M:%S %Y")
        candidates = set()
        # lstart omits the UTC offset: a repeated local hour cannot declare which epoch it names.
        for dst in (0, 1):
            candidate = time.mktime(local[:8] + (dst,))
            if time.localtime(candidate)[:6] == local[:6]:
                candidates.add(candidate)
        return candidates.pop() if len(candidates) == 1 else None
    except (ValueError, OverflowError, OSError):
        return None


def kept_epoch(pid: int) -> float | None:
    """Unix start seconds counted from the boot instant the agent kept (Go's `proc.KeptEpoch`), or None
    where it kept none: the clock a file's time was written by before a step `started_epoch` has followed."""
    ticks, boot = boot_ticks(pid), _kept_boot()
    return None if ticks is None or boot is None else boot + int(ticks) / os.sysconf("SC_CLK_TCK")


def _user_data_dir(args: list[str] | None) -> str | None:
    if not args or any(a == "--type" or a.startswith("--type=") for a in args[1:]):
        return None
    values = []
    for i, arg in enumerate(args[1:], 1):
        if arg == "--user-data-dir":
            if i + 1 >= len(args) or not args[i + 1] or args[i + 1].startswith("-"):
                return None
            values.append(args[i + 1])
        elif arg.startswith("--user-data-dir="):
            values.append(arg.partition("=")[2])
    return values[0] if len(values) == 1 and values[0] else None


def _ancestors(pid: int, hops: int = 8) -> list[int]:
    chain, p = [], pid
    for _ in range(hops):
        chain.append(p)
        q = parent_of(p)
        if not q or q == 1:
            break
        p = q
    return chain


def instance_of(pid: int) -> tuple[str, int] | None:
    """The nearest non-helper ancestor naming a user-data-dir, read from its exact argv."""
    for ancestor in _ancestors(pid)[1:]:
        udd = _user_data_dir(process_argv(ancestor))
        if udd:
            return udd, ancestor
    return None


def verify_instance(pid: int, app_pid: int, udd: str) -> bool:
    """A live ancestor naming exactly this user-data-dir, not a substring of shell display text."""
    if not isinstance(udd, str) or not udd or app_pid == pid or app_pid not in _ancestors(pid):
        return False
    return instance_of(pid) == (udd, app_pid)


def runtime_of(pid: int, provider: str = "claude") -> dict | None:
    """The v3 runtime record for `pid`: one native capture, or None."""
    b = birth(pid)
    node = node_id() if b else None
    if not b or not node:
        return None
    return {"provider": provider, "node": node, "pid": int(pid), "birth_sec": b[0], "birth_usec": b[1]}


def encode_v3(observation: dict, runtime: dict | None) -> dict:
    """The v3 form of an observation for `runtime`: both fields together, or the input unchanged."""
    if not runtime:
        return observation
    return {**observation, "v": 3, "runtime": dict(runtime), "runtime_id": identity(runtime)}


# The shape of a runtime id, with the provider left open. Which providers there are is the
# registry's answer and it is asked when an id is checked, not when this module loads: baked in
# at import, the list had to be edited alongside every registration, so a harness added in one
# place enrolled and was then refused at `bind:` by a grammar that had never heard of it.
# `machine_harness` imports this module, so the import here is deferred rather than hoisted.
_SHAPE = re.compile(r"^([^:]+):([0-9a-f]{32}):(v3:)?[0-9a-f]{64}$")


def provider_of(runtime_id: str) -> str | None:
    """The provider a runtime id names, whether or not it is one this machine knows."""
    m = _SHAPE.fullmatch(runtime_id or "")
    return m.group(1) if m else None


def node_of(runtime_id: str) -> str | None:
    """The minted node a runtime id names — the same term an enrolment's identity carries
    (doc 28 §4), read through this module's grammar rather than off a split."""
    m = _SHAPE.fullmatch(runtime_id or "")
    return m.group(2) if m else None


def valid(runtime_id: str) -> bool:
    """Whether this is a runtime id of a harness the registry answers for."""
    import machine_harness
    return machine_harness.of(provider_of(runtime_id)) is not None


def generation(runtime_id: str) -> int:
    """2 for an id hashed from `lstart` (no generation segment), 3 for one that names it."""
    return 3 if ":v3:" in runtime_id else 2


def identity(runtime: dict) -> str:
    """The v3 runtime id: provider, node, the generation, and the hash of pid and kernel birth."""
    digest = hashlib.sha256(f"{runtime['pid']}|{runtime['birth_sec']}|{runtime['birth_usec']}".encode()).hexdigest()
    return f"{runtime['provider']}:{runtime['node']}:v3:{digest}"


def _session_dirs() -> list[Path]:
    """Every Claude home's registry here: the configured one, and each `~/.claude*`."""
    homes = [Path(os.environ["CLAUDE_CONFIG_DIR"])] if os.environ.get("CLAUDE_CONFIG_DIR") else []
    return [h / "sessions" for h in [*homes, *Path.home().glob(".claude*")]]


def registered_session(pid: int) -> str | None:
    """The session Claude Code's own registry says `pid` serves (`<config>/sessions/<pid>.json`),
    or None where no home on this machine holds a row for it."""
    for row in (d / f"{pid}.json" for d in _session_dirs()):
        try:
            sid = json.loads(row.read_text()).get("sessionId")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(sid, str) and sid:
            return sid
    return None


def ancestry(limit: int = 16) -> tuple[list[int], str]:
    """This process and up to `limit` of its forebears, nearest first, along the kernel's own
    parentage (`parent_of`), and why the walk stopped: "root" where the last one's parent is launchd
    or init, so every forebear was read; "unread" at a parent no call could read; "outside" at a
    parent outside this process's namespace (0); "cycle" at a parent already walked; "limit" where
    the chain runs deeper than the walk. Go's `proc.Ancestry` walks the same edges, its hops this
    limit plus one. The first Claude process among them — the one a registry row names — is the
    session this process hangs off, where the environment it inherited cannot say (#6500)."""
    out = [os.getpid()]
    while True:
        parent = parent_of(out[-1])
        if parent == 1:
            return out, "root"
        if parent is None:
            return out, "unread"
        if parent <= 0:
            return out, "outside"
        if parent in out:
            return out, "cycle"
        if len(out) > limit:
            return out, "limit"
        out.append(parent)


def ancestor_pids(limit: int = 16) -> list[int]:
    """This process and its forebears, nearest first (`ancestry`)."""
    return ancestry(limit)[0]


# The largest registry row read, as the Go census's `recordBytes`, and the deepest nesting it may hold.
ROW_BYTES = 65536
ROW_DEPTH = 32
# The two fields a row is read by, in the one grammar Go's `readRow` takes too (#12752): a session id,
# and the process's start as boot ticks or as `ps -o lstart` prints it.
_ROW_SESSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z._:-]{0,255}")
_ROW_TICKS = re.compile(r"[0-9]{1,20}")
_ROW_LSTART = re.compile(r"[A-Z][a-z]{2} [A-Z][a-z]{2} {1,2}[0-9]{1,2} [0-9]{2}:[0-9]{2}:[0-9]{2} [1-9][0-9]{3}")


def _no_constant(name: str):
    raise ValueError(f"{name} is not JSON")


def _row_depth(raw: bytes) -> int:
    """The deepest nesting of arrays and objects in `raw`, outside its strings."""
    depth = deepest = 0
    inside = escaped = False
    for b in raw:
        if inside:
            if escaped:
                escaped = False
            elif b == 0x5C:
                escaped = True
            elif b == 0x22:
                inside = False
        elif b == 0x22:
            inside = True
        elif b in (0x5B, 0x7B):
            depth += 1
            deepest = max(deepest, depth)
        elif b in (0x5D, 0x7D):
            depth -= 1
    return deepest


def row_reading(raw: bytes, pid: int, epoch, ticks) -> tuple[str | None, str]:
    """The session a Claude registry row's bytes say `pid` serves, and why none where it names none:
    "stale" for a whole row for an earlier process at that pid, "malformed" for anything that is not
    a whole row for it, "unborn" where the process's start cannot be read. `epoch` and `ticks` read
    the live process's start, as `started_epoch` and `boot_ticks` do. Go's `readRow` reads the same
    bytes to the same answer: `machine/internal/workers/testdata/claude_rows.json` holds both to it.

    A whole row is UTF-8 JSON of at most `ROW_BYTES`, nested at most `ROW_DEPTH` deep, with no NaN or
    Infinity: an object whose integer `pid` is this one, whose `sessionId` and `procStart` fit their
    grammar, and whose ticks fit 64 bits."""
    if len(raw) > ROW_BYTES:
        return None, "malformed"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, "malformed"
    if _row_depth(raw) > ROW_DEPTH:
        return None, "malformed"
    try:
        row = json.loads(text, parse_constant=_no_constant, parse_int=lambda s: int(s) if len(s) <= 20 else None)
    except ValueError:
        return None, "malformed"
    if not isinstance(row, dict):
        return None, "malformed"
    owner, sid, start = row.get("pid"), row.get("sessionId"), row.get("procStart")
    if type(owner) is not int or owner != pid or not isinstance(sid, str) or not _ROW_SESSION.fullmatch(sid) \
            or not isinstance(start, str):
        return None, "malformed"
    if _ROW_TICKS.fullmatch(start):
        if int(start) >= 2 ** 64:
            return None, "malformed"
        now = ticks()
        if now is None:
            return None, "unborn"
        return (sid, "") if now == start else (None, "stale")
    if not _ROW_LSTART.fullmatch(start):
        return None, "malformed"
    try:
        from datetime import datetime, timezone
        when = datetime.strptime(" ".join(start.split()), "%a %b %d %H:%M:%S %Y") \
            .replace(tzinfo=timezone.utc).timestamp()
    except (ValueError, OverflowError):
        return None, "malformed"
    born = epoch()
    if born is None:
        return None, "unborn"
    return (sid, "") if math.floor(born) == int(when) else (None, "stale")


def _epoch_of(pid: int) -> float | None:
    try:
        return started_epoch(pid)
    except OSError:
        return None


def serving_row(pid: int, sessions: Path) -> tuple[str | None, str]:
    """The session Claude's own registry says `pid` serves, under the one home `sessions` names,
    when the live process at that pid started when the row says it did, and why none where it
    names none: "absent" where no row is, "unreadable" where a row is and no read returned it, a
    dangling link among them, or `row_reading`'s why for the row read.

    One home, where `registered_session` spans them all: this answers whose process this is, and
    another account's row must not answer for it."""
    path = sessions / f"{pid}.json"
    try:
        with open(path, "rb") as f:
            raw = f.read(ROW_BYTES + 1)
    except FileNotFoundError:
        return None, ("unreadable" if os.path.lexists(path) else "absent")
    except OSError:
        return None, "unreadable"
    return row_reading(raw, pid, lambda: _epoch_of(pid), lambda: boot_ticks(pid))


def serving_session(pid: int, sessions: Path) -> str | None:
    """The session `serving_row` reads, None where that home holds no vouched row."""
    return serving_row(pid, sessions)[0]


def claude_pid(psession: str | None = None, timeout: float = 1.0) -> int | None:
    """The pid Claude exports, unless it is another session's. A Claude started from inside a
    session's Bash tool inherits that session's `CLAUDE_PID` (doc 08), and a runtime derived from
    it names the parent: its binds, captures and machine actions then pin the wrong process, as a
    rehome's did on 2026-10-12. So a pid the registry gives to a session other than `psession` is
    not this one's, and the live process the registry gives to `psession` is asked instead."""
    v = os.environ.get("CLAUDE_PID", "").strip()
    if not (v.isascii() and v.isdigit() and int(v) > 1 and process_start(int(v), timeout)):
        return None
    other = registered_session(int(v)) if psession else None
    if other is None or other == psession:
        return int(v)
    for row in (r for d in _session_dirs() for r in d.glob("*.json")):
        if row.stem.isdigit() and registered_session(int(row.stem)) == psession and process_start(int(row.stem), timeout):
            return int(row.stem)
    return None


def hook_parent(timeout: float = 1.0) -> int:
    """The Claude Code process a command hook runs under. Claude runs a hook through `/bin/sh -c`;
    macOS's sh execs the command, so the hook's parent is Claude, while dash, Ubuntu's sh, forks it
    and the parent is a shell gone when the hook ends. The pid Claude exports is asked first."""
    return claude_pid(os.environ.get("CLAUDE_CODE_SESSION_ID"), timeout) or os.getppid()


def derive(provider: str = "claude", pid: int | None = None, timeout: float = 1.0,
           session: str | None = None) -> str | None:
    """The id of the process `pid` (default: the Claude process this hook runs under) as an
    incarnation, or None when its start time cannot be read — an observation then carries no
    runtime id. `session` names the session too, for a harness whose one process serves many
    (`proc.DeriveSession`, its Go twin)."""
    if bearer_file.launched():
        return _placed_runtime(provider, pid, timeout)
    pid = hook_parent(timeout) if pid is None else pid
    try:
        start = process_start(pid, timeout)
        node = node_id() if start else None
    except Exception:
        return None
    if not start or not node:
        return None
    parts = f"{pid}|{start}|{session}" if session else f"{pid}|{start}"
    return f"{provider}:{node}:{hashlib.sha256(parts.encode()).hexdigest()}"


def _descends(pid: int, placed: int | None, hops: int = 32) -> str:
    """Where `pid` stands against the process the launch's start placed: `under` it, `outside` it,
    or `unreadable` where a parent link on the way could not be read. The harness may run its
    session in a child of the placed process, and that child is what exports its own pid; the
    kernel's parent links, which the child cannot forge (`parent_of`), tie it to the placed one."""
    for _ in range(hops):
        pid = parent_of(pid)
        if pid is None:
            return "unreadable"
        if pid == placed:
            return "under"
        if pid <= 1:
            break
    return "outside"


# Why a sandboxed launch's runtime id was not answered, for the refusal that follows (bind).
unwitnessed = ""


def _placed_runtime(provider: str, pid: int | None, timeout: float) -> str | None:
    """A sandboxed launch's runtime id, as its agent witnessed it outside the cage, which lists no
    process and reads none's birth: the process the launch's start placed, or None, saying why in
    `unwitnessed`. A pid asked for is the placed one, or under it, only where the agent names it."""
    global unwitnessed
    unwitnessed = ""
    from local_workspace import launch_process
    try:
        placed = launch_process(timeout)
    except OSError as why:
        unwitnessed = str(why)
        return None
    runtime = placed["runtime"]
    if not runtime.startswith(provider + ":"):
        unwitnessed = f"its agent placed {runtime.split(':', 1)[0]}, not {provider}"
    elif pid is not None and pid != placed.get("pid") and (
            "pid" not in placed or (where := _descends(pid, placed["pid"])) != "under"):
        unwitnessed = (f"its agent names no process its start placed, so it vouches for none, {pid} among them"
                       if "pid" not in placed else
                       f"its agent placed process {placed['pid']}, not {pid}"
                       + (", and a parent link of it could not be read" if where == "unreadable" else ""))
    else:
        return runtime
    return None


if __name__ == "__main__":
    print(derive() or "")
