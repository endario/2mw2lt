"""The workspace: one directory per repository, shared by every worktree of it."""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import spool

# A repository as a clone records it in `steering.repository`: owner/name (#11130).
_OWNER_NAME = __import__("re").compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")


# How long a read of this machine's own state (git, ps, the workspace lookup) waits before it says the
# machine is busy. A loaded host schedules a process late, not never: under ten seconds a healthy read was
# refused as a stuck one, and each caller then misreported the miss. The one number for a client
# that is not inside a hook, which keeps to the timeout it is registered with (`Budget`).
LOCAL_READ_SECONDS = 30.0
# An operator's own number, for a machine that needs more, and what a test sets to see a miss without waiting.
try:
    LOCAL_READ_SECONDS = float(os.environ.get("STEERING_LOCAL_READ_SECONDS") or LOCAL_READ_SECONDS)
    if not 0 < LOCAL_READ_SECONDS <= 3600:    # not inf, not nan, not a wait a thread's join refuses
        raise ValueError
except ValueError:
    LOCAL_READ_SECONDS = 30.0


class LocalReadTimeout(subprocess.TimeoutExpired):
    """A read of this machine's own state that did not answer in time, naming the read and how long it
    waited. The one error every such miss raises: a caller refuses in these words or carries on with the
    read undone, and never turns it into a verdict about the checkout ("not a Git checkout", unbound, no
    repository). A `TimeoutExpired`, so a caller that already catches those still does."""

    def __init__(self, read: str, waited: float, why: str = ""):
        super().__init__(read, waited)
        self.read, self.waited, self.why = read, waited, why

    def __str__(self) -> str:
        return f"{self.read} took longer than {self.waited:g}s; {self.why or 'the machine is busy, so run it again'}"


def local_read(args: list[str], read: str, timeout: float | None = LOCAL_READ_SECONDS,
               **kwargs) -> subprocess.CompletedProcess:
    """`subprocess.run(args)` held to `timeout`, a miss raised as `LocalReadTimeout` naming `read`."""
    try:
        return subprocess.run(args, timeout=timeout, **kwargs)
    except subprocess.TimeoutExpired:
        raise LocalReadTimeout(read, timeout) from None


class Budget:
    """A deadline that several reads share: a hook's registered timeout less what its own start and answer
    need. Each read gets what is left, and a read begun with none left, or still running at the deadline,
    raises `LocalReadTimeout` saying `why`, so a guard that fails closed says that the budget ended and which
    read it ended in. The clock is a parameter: a test moves it by hand and sleeps for nothing."""

    def __init__(self, seconds: float, why: str, clock=time.monotonic, started: float | None = None):
        self.seconds, self.why, self._clock = seconds, why, clock
        self._end = (clock() if started is None else started) + seconds

    def left(self, read: str) -> float:
        remaining = self._end - self._clock()
        if remaining <= 0:
            raise LocalReadTimeout(read, self.seconds, f"{self.why} (no time was left to begin this read)")
        return remaining

    def run(self, args: list[str], read: str, **kwargs) -> subprocess.CompletedProcess:
        timeout = self.left(read)   # outside the try: it raises a TimeoutExpired of its own
        try:
            return subprocess.run(args, timeout=timeout, **kwargs)
        except subprocess.TimeoutExpired:
            raise LocalReadTimeout(read, self.seconds, f"{self.why} (this read was still running when it ended)") from None


# What the guards are registered with: hooks/hooks.json, codex/hooks.json, zcode/hooks/hooks.json and .claude/settings.json give
# trap_guard and delete_guard five seconds each, which busy_host_reads_test.py reads back. A guard's reads end
# a second before that, so it can still answer, refusing and saying why, instead of being killed unheard.
GUARD_HOOK_SECONDS = 5.0
HOOK_MARGIN_SECONDS = 1.0


def hook_budget(registered: float = GUARD_HOOK_SECONDS, started: float | None = None, clock=time.monotonic) -> Budget:
    """The budget a hook registered with `registered` seconds keeps its reads to, counted from `started`
    (the moment its process began, where the hook knows it)."""
    return Budget(registered - HOOK_MARGIN_SECONDS,
                  f"the hook's {registered:g}s timeout would end first, so run the command again", clock, started)


# What a client's chain of local reads waits at most before it answers, on a host where every read is
# slow but answers (#13123). The waits that are a frames client's own — the Claude module's, and the zcode
# server's once it has replied — are sized from the chain, which client_read_chains_test.py counts from
# the clients themselves: a shorter one cuts a healthy client, and the cut is then misreported. Inside a
# call the host bounds — zcode's 30 s, Codex's 60 s — a client gets what the call has left, and one that
# cannot finish in it is cut there and refused in words.
# One workspace lookup is two reads: the file walk, then `git` where the files do not answer (`common_root`).
LOOKUP_READS = 2
# The part of a write's wait that is not a lookup: a resend starts only while the call is under door's
# RESEND_BUDGET, and the attempt a last one starts then waits for its own answer (`session_routes`'s
# WRITE_TIMEOUT). client_read_chains_test.py reads both back.
RESEND_SECONDS = 40.0
# The workspace lookups one attempt of `session_routes.post` makes before it sends, where STEERING_DOOR is
# not in the environment: the door read for the machine credential, and again for the base.
ATTEMPT_LOOKUPS = 2
# The walk that names a Claude session, its process's forebears one read each (`runtime_id.ancestry`): as
# many hops as the walk reads, and what one costs where neither `/proc` nor libproc answers it
# (`runtime_id._ppid`, a `ps`). Both answer with no process, so the longest chain is a host with neither,
# which the guard counts and reads these back.
ANCESTRY_HOPS = 17
HOP_SECONDS = 1.0


def client_seconds(lookups: int, walks: int = 0, hops: int = 0, write: bool = False) -> float:
    """The wait that covers a client's chain before it answers: `lookups` workspace lookups, `walks` reads
    of the process table (`zcode_binding`'s walk of a client's forebears, one a forebear: the client, the
    server that ran it, the runtime), `hops` of the ancestry walk, and, where `write` is true, one write
    with its resends — the last attempt's lookups besides, as its resends are budgeted from the call's
    start. The one attempt a credential renewed mid-call costs is not counted."""
    return (LOOKUP_READS * lookups * LOCAL_READ_SECONDS + walks * LOCAL_READ_SECONDS + hops * HOP_SECONDS
            + (RESEND_SECONDS + ATTEMPT_LOOKUPS * LOOKUP_READS * LOCAL_READ_SECONDS if write else 0.0))


def workspace_root(anchor: Path | None = None, timeout: float | None = None) -> Path:
    """The parent of the Git common directory reached from `anchor` (default: this file's
    directory). `STEERING_WORKSPACE` overrides it so a guard can point a real daemon at a
    scratch workspace."""
    override = os.environ.get("STEERING_WORKSPACE")
    if override:
        return Path(override)
    root = common_root(anchor if anchor is not None else Path(__file__).resolve().parent, timeout)
    return placed_served(root) or root


def hooks_root(anchor: Path, timeout: float | None = None) -> Path:
    """Where the hook pack that fires for a session at `anchor` lives: the clone itself when it is one
    the agent placed in another source, whose own settings Claude loads, though its workspace is the
    served root (#11130); `workspace_root` for every other checkout. Repinning and checking the
    served root's pack from a placed clone would test hooks that never fire there."""
    root = common_root(anchor, timeout)
    return root if placed_served(root) else workspace_root(anchor, timeout)


def placed_served(root: Path) -> Path | None:
    """The served root a clone the agent placed in another of the workspace's sources answers for
    (#11130): its `steering.served`, which the agent writes into the clone's own configuration as it
    cuts it. None for any other checkout, or for a served root that is not a directory. A session
    resumed or rehomed in such a clone is told no STEERING_WORKSPACE, and its hold, enrolment and
    records still belong to the served root the agent serves, never to the clone. The configuration
    file is read, never git asked: this runs in every hook, under its budget (#3064). A folder whose
    repositories a checkout's workspace took in answers for that checkout."""
    served = named_served(root)
    if not served and not _is_checkout(root) and (beside := _folder_serves(root)) not in (None, root):
        _trusted_folder(root)
        return beside
    if not served or not os.path.isabs(served) or not Path(served).is_dir():
        return None
    folder = Path(served)
    if not _is_checkout(folder):
        # What is checked is what is used: the directory the path leads to, not the links it goes through.
        folder = folder.parent.resolve() / folder.name
        if not _named_folder(folder):
            return None
        _trusted_folder(folder)
    return folder


def named_served(root: Path) -> str:
    """The `steering.served` the checkout at `root` records, unjudged, or an empty string."""
    if not own_checkout(root):
        return ""   # a folder of repositories, or whatever else only holds a file of that name
    try:
        text = (root / ".git" / "config").read_text()
    except (OSError, UnicodeDecodeError):
        return ""
    section, served = "", ""
    for raw in text.split("\n"):
        line = raw.strip()
        if line.startswith("["):
            section = line.strip("[]").strip().lower()
            continue
        key, eq, value = line.partition("=")
        if eq and section == "steering" and key.strip().lower() == "served":
            served = _config_value(value)
    return served


def _config_value(written: str) -> str:
    """The value git reads from what follows a key's `=`: its quotes taken off, its escapes read, and a comment or the
    space around it left out."""
    value, kept, quoted, at = "", 0, False, 0
    written = written.strip()
    while at < len(written):
        c = written[at]
        if c == "\\":
            at += 1
            value += {"n": "\n", "t": "\t", "b": "\b"}.get(written[at:at + 1], written[at:at + 1])
        elif c == '"':
            quoted = not quoted
        elif c in "#;" and not quoted:
            break
        else:
            value += c
        if quoted or not c.isspace():
            kept = len(value)
        at += 1
    return value[:kept]


def own_checkout(d: Path) -> bool:
    """Whether `d` is a checkout whose git directory is its own `.git`: no linked worktree, and no submodule. A
    folder's workspace is found from one alone."""
    return _is_gitdir(d / ".git")


def required_workspace_root(anchor: Path, timeout: float | None = LOCAL_READ_SECONDS,
                            configured: bool = True) -> Path:
    """The workspace an operator command must run inside.

    An installer validates its named target rather than the daemon workspace a test or local
    deployment selected through `STEERING_WORKSPACE`.
    """
    try:
        return workspace_root(anchor, timeout) if configured else common_root(anchor, timeout)
    except UntrustedFolder as error:
        raise SystemExit(error.stderr) from None
    except subprocess.CalledProcessError as error:
        if "not a git repository" not in error.stderr:
            raise
        raise SystemExit(
            "this is not a workspace; run it from one that `/2mw2lt:install` has wired"
        ) from None
    except LocalReadTimeout as expired:
        # A loaded machine, named as one rather than left as a traceback (#3064), in the read's own words.
        raise SystemExit(str(expired)) from None


def common_root(anchor: Path, timeout: float | None = None) -> Path:
    """The parent of the Git common directory: one root for a repository and all its worktrees.

    Read from the files git itself reads where their shape is the ordinary one. A `git` process
    under a budget waited seconds to be scheduled on a loaded machine, and each budget was a
    cliff: a hook dropped its observation and the Stop hook stopped asking for a hold (#3064).

    A folder of repositories is no repository (stage 2 design S1): it is its own root, by the binding
    install wrote in it, for whatever lies in it and in none of its checkouts."""
    found = _common_dir(anchor, timeout)
    if isinstance(found, Folder):
        return found.root
    if found is not None:
        return found.parent
    # A caller tells no repository from git's other failures by its words, so they are asked for untranslated.
    env = {name: value for name, value in os.environ.items() if name not in _REDIRECTIONS} | {"LC_ALL": "C"}
    out = local_read(["git", "-C", str(anchor), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                     f"the workspace lookup from {anchor}", timeout,
                     capture_output=True, text=True, check=True, env=env)
    return Path(out.stdout.strip()).parent


def folder_root(anchor: Path, timeout: float | None = None) -> Path | None:
    """The folder of repositories `anchor` is or lies in, outside every checkout, or None where it is git's to say."""
    found = _common_dir(anchor, timeout)
    return found.root if isinstance(found, Folder) else None


# Inherited from a caller, as from git itself in a linked worktree, these answer for the caller's
# repository instead of the directory asked about (#12254). `gitenv` in machine/ drops the same.
_REDIRECTIONS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_CEILING_DIRECTORIES")

# Each changes where git looks or what it accepts, so a lookup that honours none is asked of git.
_GIT_ENV = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_CEILING_DIRECTORIES",
            "GIT_DISCOVERY_ACROSS_FILESYSTEM")


_HEAD = re.compile(rb"ref:\s*refs/|[0-9a-fA-F]{40}")


def _is_gitdir(d: Path, common: Path | None = None) -> bool:
    """HEAD, objects and refs, with a HEAD git would read (its validate_headref): a symbolic ref, a link to
    one, or an object name. A linked worktree's directory keeps the last two in `common`."""
    head = d / "HEAD"
    try:
        if head.is_symlink() and os.readlink(head).startswith("refs/"):
            named = True
        else:
            named = head.is_file() and _HEAD.match(head.read_bytes()[:255]) is not None
    except OSError:
        return False
    common = common or d
    return named and (common / "objects").is_dir() and (common / "refs").is_dir()


def _pointer(text: str) -> str | None:
    """A pointer file's content when the file is that and one newline, else None: git reads
    padding otherwise than stripping it would, so anything else is left to git."""
    path = text[:-1] if text.endswith("\n") else text
    return path if path and path == path.strip() and "\n" not in path else None


def _mine(p: Path) -> bool:
    return os.stat(p).st_uid == os.geteuid()


@dataclass(frozen=True)
class Folder:
    """A folder of repositories, wired by install and itself no repository (stage 2 design S1)."""
    root: Path


# `checkout_binding.BINDING`, spelt here because this module is in every client's closure and that one is not.
_BINDING = Path(".claude") / "steering-workspace"
_WORKSPACE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _named_folder(d: Path) -> bool:
    """Whether the binding in `d` names a workspace this login's own registry, outside `d`, holds as `d`, or as a
    checkout's that took in the repositories of `d`."""
    return _folder_serves(d) is not None


def _folder_serves(d: Path) -> Path | None:
    """The root of the workspace the folder `d` is of: `d`, or the checkout whose workspace took in what it holds."""
    try:
        if not stat.S_ISREG(os.lstat(d / _BINDING).st_mode):
            return None
        bound = (d / _BINDING).read_text().strip()
        if not _WORKSPACE_ID.fullmatch(bound):
            return None
        where = os.environ.get("STEERING_AGENT_REGISTRY") or Path.home() / ".config" / "2mw2lt" / "workspaces"
        entry = json.loads((Path(where) / f"{bound}.json").read_text())
        if "around" in entry:
            return Path(entry["root"]) if os.path.samefile(entry["around"]["folder"], d) and own_checkout(Path(entry["root"])) else None
        return d if os.path.samefile(entry["root"], d) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


class UntrustedFolder(subprocess.CalledProcessError):
    """A folder this login's registry names, which another login could configure its clients through. It is a
    lookup that found no workspace, as git's own refusal is, and `stderr` says why."""

    def __init__(self, folder: Path, theirs: Path):
        super().__init__(128, ["workspace lookup", str(folder)], "",
                         f"{folder} is a workspace, but another login could change {theirs}, so nothing in it is "
                         "followed; make it writable by you alone, then run this again")

    def __str__(self) -> str:
        return self.stderr


def _trusted_folder(d: Path) -> None:
    if theirs := others_folder(d):
        raise UntrustedFolder(d, theirs)


def others_folder(d: Path, installed: bool = True) -> Path | None:
    """The first path another login could configure `d`'s clients through, or None. Its binding and `.env` choose
    the door credentials go to, so they and each directory holding them are this login's own, no link, and
    writable by no other, and each directory above is so or root's, as ssh asks of its own files. A sticky
    directory above is one whose entries only their owners move. Before it is `installed`, what is missing is
    install's to make."""
    if theirs := others_directory(d):
        return theirs
    try:
        for p, kind in ((d / ".claude", stat.S_ISDIR), (d / _BINDING, stat.S_ISREG), (d / ".env", stat.S_ISREG)):
            try:
                st = os.stat(p, follow_symlinks=False)
            except FileNotFoundError:
                if p.name == ".env" or not installed:
                    continue
                raise
            if not kind(st.st_mode) or st.st_uid != os.geteuid() or _others_write(p, st):
                return p
    except OSError as e:
        return Path(e.filename or d)
    return None


def others_directory(d: Path) -> Path | None:
    """`d` or the first directory above it another login could change, or None (`others_folder`)."""
    try:
        st = os.stat(d, follow_symlinks=False)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or _others_write(d, st):
            return d
        for p in d.parents:
            st = os.stat(p, follow_symlinks=False)
            if st.st_uid not in (0, os.geteuid()) or (not st.st_mode & stat.S_ISVTX and _others_write(p, st)):
                return p
    except OSError as e:
        return Path(e.filename or d)
    return None


def _others_write(p: Path, st: os.stat_result) -> bool:
    if st.st_mode & stat.S_IWOTH:
        return True
    if st.st_mode & stat.S_IWGRP and not _own_group(p, st.st_gid):
        return True
    return sys.platform == "darwin" and _acl_grants_write(p)


def _own_group(p: Path, gid: int) -> bool:
    """Whether `gid` is the private group Linux gives a login, whose umask then leaves its files group-writable.
    An access list's grants show in the same mode bits, so a path with one is not judged by its group."""
    import grp
    import pwd
    try:
        login, group = pwd.getpwuid(os.geteuid()), grp.getgrgid(gid)
        listed = hasattr(os, "listxattr") and "system.posix_acl_access" in os.listxattr(p, follow_symlinks=False)
    except (KeyError, OSError):
        return False
    if listed or gid != login.pw_gid or group.gr_name != login.pw_name or set(group.gr_mem) - {login.pw_name}:
        return False
    # A login whose primary group it is, is in no list of the group's own.
    return not any(other.pw_gid == gid and other.pw_uid != login.pw_uid for other in pwd.getpwall())


# What lets its holder change a file, or what a directory holds, in macOS's access lists.
_ACL_WRITES = {"write", "append", "delete", "delete_child", "writesecurity", "chown"}


def _acl_grants_write(p: Path) -> bool:
    """Whether a macOS access list lets anyone write `p`: the mode bits do not show one."""
    import ctypes
    libc = ctypes.CDLL(None)
    libc.acl_get_link_np.restype = libc.acl_to_text.restype = ctypes.c_void_p
    libc.acl_get_link_np.argtypes = [ctypes.c_char_p, ctypes.c_int]
    libc.acl_to_text.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    libc.acl_free.argtypes = [ctypes.c_void_p]
    acl = libc.acl_get_link_np(os.fsencode(p), 0x100)   # ACL_TYPE_EXTENDED
    if not acl:
        return False
    text = libc.acl_to_text(acl, None)
    try:
        # `user:<uuid>:<name>:<uid>:allow,<flags>:<permission>,…`, one a line after a header
        entries = [line.split(":") for line in ctypes.string_at(text).decode().splitlines()[1:]] if text else [["allow", "write"]]
    finally:
        libc.acl_free(acl)
        if text:
            libc.acl_free(text)
    return any(e[-2].split(",")[0] == "allow" and _ACL_WRITES & set(e[-1].split(",")) for e in entries if len(e) > 1)


def _in_gitdir(d: Path) -> bool:
    """Whether git would take `d` itself for a git directory, a bare repository or a worktree's."""
    if not os.path.lexists(d / "HEAD"):
        return False
    pointer = d / "commondir"
    if not os.path.lexists(pointer):
        return _is_gitdir(d)
    try:
        target = _pointer(pointer.read_bytes().decode()) if pointer.is_file() else None
    except (OSError, UnicodeDecodeError):
        return False
    return target is not None and _is_gitdir(d, (d / target).resolve())


def _is_checkout(d: Path) -> bool:
    """Whether `d` holds a `.git` that is a git directory or says where one is, sound or not: any other
    file or directory of that name makes `d` no checkout."""
    dotgit = d / ".git"
    if dotgit.is_dir():
        return _is_gitdir(dotgit)
    return dotgit.is_file() and dotgit.read_bytes().startswith(b"gitdir:")


def _read_folder(here: Path) -> Folder | None:
    """The bound folder `here` is in, unless a checkout or a git directory is nearer; one another login could
    change raises `UntrustedFolder`, never a root further up. Unlike git's, the search crosses a filesystem
    boundary: a folder may hold a mount."""
    for d in (here, *here.parents):
        if _is_checkout(d) or _in_gitdir(d):
            return None
        if _named_folder(d):
            _trusted_folder(d)
            return Folder(d)
    return None


def _read_common_dir(anchor: Path) -> Path | Folder | None:
    here = anchor.resolve()
    if not here.is_dir():
        return None   # git -C refuses it, and so must the lookup
    if folder := _read_folder(here):
        return folder
    if any(name in os.environ for name in _GIT_ENV):
        return None
    device = here.stat().st_dev
    for d in (here, *here.parents):
        if d.stat().st_dev != device:
            return None   # git stops at a filesystem boundary
        dotgit = d / ".git"
        if dotgit.is_symlink():
            return None
        if dotgit.is_dir():
            gitdir = dotgit
        elif dotgit.is_file():
            line = dotgit.read_bytes().decode()
            target = _pointer(line[len("gitdir: "):]) if line.startswith("gitdir: ") else None
            if target is None or not _mine(dotgit):
                return None
            gitdir = (d / target).resolve()
        elif (d / "HEAD").exists():
            return None   # a bare repository, or inside a git directory by another road
        else:
            continue
        if not (_mine(d) and _mine(gitdir)):
            return None   # git's safe.directory decides a checkout another user owns
        pointer = gitdir / "commondir"
        if pointer.is_file():
            if not (gitdir / "HEAD").is_file():
                return None
            target = _pointer(pointer.read_bytes().decode())
            if target is None:
                return None
            common = (gitdir / target).resolve()
        else:
            common = gitdir
        # A HEAD padded otherwise than git writes it is git's to judge.
        return common if _is_gitdir(common) and _pointer((common / "HEAD").read_bytes().decode()) else None
    return None


def _common_dir(anchor: Path, timeout: float | None = None) -> Path | Folder | None:
    """The bound folder `anchor` is in, or the common directory read from `.git`, a worktree's
    pointers and HEAD on the way up from it, or None where `common_root` asks git instead: an anchor that is not a directory, a
    symlinked or foreign-owned `.git`, a padded pointer, a bare repository, a filesystem boundary,
    a HEAD git would not read, or an environment that redirects git. The reads run on a thread
    held to `timeout`, so a stalled mount is refused as a slow `git` would be."""
    def read():
        try:
            return _read_common_dir(anchor)
        except UntrustedFolder as e:
            return e
        except (OSError, ValueError, RuntimeError):
            return None

    def answer(found):
        if isinstance(found, UntrustedFolder):
            raise found
        return found
    if timeout is None:
        return answer(read())
    import threading
    got: list = []
    # A daemon thread, which a stalled read cannot keep the process alive for.
    t = threading.Thread(target=lambda: got.append(read()), daemon=True)
    t.start()
    t.join(timeout)
    if not got:
        raise LocalReadTimeout(f"the workspace lookup from {anchor}", timeout)
    return answer(got[0])


def origin_slug(anchor: Path, timeout: float | None = LOCAL_READ_SECONDS) -> str | None:
    """`owner/name` from this checkout's `origin`, or None when it has no usable one.

    The one fact about a checkout that is the same on every machine holding it. A path is
    not: the same repository is cloned to a different directory, under a different name,
    on the next machine.
    """
    return _origin_slug(origin_url(anchor, timeout))


def checkout_slug(anchor: Path, timeout: float | None = LOCAL_READ_SECONDS) -> str | None:
    """The checkout's forge repository, or its bound workspace's for a local worker mirror, or None
    when it names none: `checkout_repository` without the why.

    Keep named installation targets on `origin_slug`: a worker's workspace binding must not
    relabel a local repository an operator is installing separately.
    """
    try:
        return checkout_repository(anchor, timeout)
    except LocalReadTimeout:
        raise  # a busy machine is not a checkout that names none
    except CheckoutUnnamed:
        return None


class CheckoutUnnamed(Exception):
    """A checkout that cannot name its forge repository, or its branch, and why: a cause git's own
    answer gives, never the origin's value, which may embed a credential."""


class NotACheckout(CheckoutUnnamed):
    """A directory that is no git checkout at all: the one cause a caller may answer with its
    workspace's repository instead, since nothing here names one of its own. Git that cannot answer,
    an origin it cannot read and the rest keep their own cause."""


class CheckoutMarkerInvalid(CheckoutUnnamed):
    """A clone whose recorded `steering.repository` names no repository: a caller never passes it
    over for another checkout's, which would read the hub's for a clone of another repository."""


class CheckoutReadTimeout(CheckoutUnnamed, LocalReadTimeout):
    """A git read of the checkout that did not answer in time: a checkout that cannot be named for now,
    and, as a `LocalReadTimeout`, the machine being busy rather than anything wrong with the checkout. A
    caller that falls back when a checkout names nothing re-raises it as the latter."""

    def __init__(self, read: str, waited: float):
        LocalReadTimeout.__init__(self, read, waited)


def _git(anchor: Path, args: list[str], timeout: float | None, *, local_only: bool = False) -> subprocess.CompletedProcess:
    """One git read in the checkout, its failure to answer or to start raised as `CheckoutUnnamed`,
    and an answer that is not UTF-8 too, said without the bytes, which may be an origin's credential."""
    # Git 2.39 predates --no-lazy-fetch. Deny every transport as well,
    # so a missing object in a partial clone never prompts a network read.
    env = None
    if local_only:
        env = {name: value for name, value in os.environ.items() if name not in _REDIRECTIONS}
        env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    try:
        return subprocess.run(["git", "-C", str(anchor), *args], capture_output=True, text=True, encoding="utf-8",
                              errors="strict", timeout=timeout, env=env)
    except UnicodeDecodeError:
        raise CheckoutUnnamed(f"git answered {args[0]} in bytes that are not UTF-8") from None
    except subprocess.TimeoutExpired:
        raise CheckoutReadTimeout(f"git {' '.join(args)} in {anchor}", timeout) from None
    except OSError as e:
        raise CheckoutUnnamed(f"git could not start ({type(e).__name__})") from None


def checkout_leftovers(anchor: Path, budget: Budget) -> list[str]:
    """What the invoking checkout shows locally at done. Remote-tracking refs can lag
    the server. Only the census judges squash merges or decides what can be removed."""
    def git(*args: str) -> subprocess.CompletedProcess:
        return _git(anchor, ["--no-optional-locks", "-c", "core.fsmonitor=false",
                             *args], budget.left("checkout snapshot"), local_only=True)

    notes = []
    try:
        dirty = git("status", "--porcelain=v1", "--untracked-files=normal", "--ignore-submodules=none")
        if dirty.returncode:
            notes.append("Could not read the working tree")
        elif dirty.stdout:
            notes.append("The working tree has uncommitted changes")
        tip = git("rev-list", "--max-count=1", "HEAD", "--not", "--remotes")
        if tip.returncode:
            notes.append("Could not compare HEAD with local remote-tracking refs")
        elif tip.stdout.strip():
            notes.append("HEAD has commits absent from local remote-tracking refs")
        paths = git("rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir")
        dirs = paths.stdout.splitlines()
        if paths.returncode or len(dirs) != 2:
            notes.append("Could not determine whether this is a linked worktree")
        elif dirs[0] != dirs[1]:
            default = git("symbolic-ref", "--quiet", "refs/remotes/origin/HEAD")
            if default.returncode not in (0, 1):
                raise CheckoutUnnamed("default branch unknown")
            ref = "origin/HEAD" if default.returncode == 0 else "origin/main"
            target = f"refs/remotes/{ref}"
            merged = git("merge-base", "--is-ancestor", "HEAD", target)
            if merged.returncode == 0:
                notes.append(f"This linked worktree remains with HEAD already in local {ref}")
            elif merged.returncode != 1:
                notes.append("The linked worktree merge status is unknown")
    except (CheckoutUnnamed, LocalReadTimeout):
        notes.append("The checkout check was incomplete")
    return notes


def _git_refused(out: subprocess.CompletedProcess, what: str) -> CheckoutUnnamed:
    """Why git refused a read it was asked: the checkout is none, or git failed reading `what`."""
    if "not a git repository" in out.stderr or "inside a git repository" in out.stderr:
        return NotACheckout("it is not a git checkout")
    return CheckoutUnnamed(f"git failed reading {what} (exit {out.returncode})")


def valid_repository(name: str) -> bool:
    """`owner/name` as coordination admits one: neither part `.` or `..`."""
    return bool(_OWNER_NAME.fullmatch(name)) and not {".", ".."} & set(name.split("/"))


def placed_checkout(anchor: Path, timeout: float | None = LOCAL_READ_SECONDS) -> bool:
    """Whether the checkout records the repository it was placed in (`steering.repository`): a clone
    cut for one of the workspace's sources, never a checkout a person made."""
    return _git(anchor, ["config", "--local", "--get", "steering.repository"], timeout).returncode == 0


def placed_repository_id(anchor: Path, timeout: float | None = LOCAL_READ_SECONDS) -> int | None:
    """GitHub's id of the repository a placed clone records it was cut for (`steering.repository-id`),
    or None for a checkout that records none. The id, not the recorded name, says which repository the
    clone works in once its source is renamed or its old name is reused (#11130): a client resolves it
    through coordination before acting. A value that is no id is refused, never read as none."""
    out = _git(anchor, ["config", "--local", "--get", "steering.repository-id"], timeout)
    if out.returncode == 1:
        return None
    if out.returncode != 0:
        raise _git_refused(out, "its configuration")
    recorded = out.stdout.removesuffix("\n")
    if not re.fullmatch(r"[1-9][0-9]{0,17}", recorded):
        raise CheckoutMarkerInvalid("its clone's steering.repository-id names no repository id")
    return int(recorded)


def checkout_repository(anchor: Path, timeout: float | None = LOCAL_READ_SECONDS) -> str:
    """The checkout's forge repository, or its bound workspace's for a local worker mirror, raising
    `CheckoutUnnamed` with the cause when it names none.

    A clone cut for one of the workspace's sources records its repository
    (`git config steering.repository`), read first: its origin is a local mirror named by the served
    root's repository, which would make every such clone the hub's (#11130). A marker that names no
    repository is refused, never passed over for the origin's.
    """
    marker = _git(anchor, ["config", "--local", "--get", "steering.repository"], timeout)
    if marker.returncode == 0:
        # The value as recorded, git's own line end aside: a padded one is refused, never trimmed.
        recorded = marker.stdout.removesuffix("\n")
        if not valid_repository(recorded):
            raise CheckoutMarkerInvalid("its clone's steering.repository names no owner/name repository")
        return recorded
    if marker.returncode != 1:
        # 1 is git's word for a key that is not set; anything else is the checkout or its config.
        raise _git_refused(marker, "its configuration")
    remote = _origin_of(anchor, timeout)
    if not _is_local(remote):
        return _forge_slug(remote)
    # A worker's clone of a local mirror names its bound workspace's repository: read as checked as
    # its own, each cause said as itself.
    bound = os.environ.get("STEERING_WORKSPACE")
    if not bound:
        raise CheckoutUnnamed("its origin is a local mirror, and no workspace it is bound to names a repository")
    try:
        hub = _origin_of(Path(bound), timeout)
        if _is_local(hub):
            raise CheckoutUnnamed("its origin is a local mirror too")
        return _forge_slug(hub)
    except LocalReadTimeout:
        raise  # the hub's read waited: still the machine being busy, not a hub that names nothing
    except CheckoutUnnamed as e:
        raise CheckoutUnnamed(f"its origin is a local mirror, and its bound workspace cannot name one: {e}") from None


def _origin_of(anchor: Path, timeout: float | None) -> str:
    """The checkout's origin URL, read checked: no origin, no checkout and git's own failure each
    raised as itself."""
    got = _git(anchor, ["remote", "get-url", "origin"], timeout)
    if got.returncode == 2:
        raise CheckoutUnnamed("it names no origin")
    if got.returncode != 0:
        raise _git_refused(got, "its origin")
    remote = got.stdout.strip()
    if not remote:
        raise CheckoutUnnamed("it names no origin")
    return remote


def _is_local(remote: str) -> bool:
    """`_local_remote`, a URL it cannot parse refused as one."""
    try:
        return _local_remote(remote)
    except ValueError:
        raise CheckoutUnnamed("its origin is not a URL git can read") from None


def _forge_slug(remote: str) -> str:
    """The forge repository a hosted origin names, held to coordination's rule: its path alone, read
    apart from its host, so a host is never taken for an owner."""
    try:
        slug = _hosted_path(remote)
    except ValueError:
        raise CheckoutUnnamed("its origin is not a URL git can read") from None
    if not slug or not valid_repository(slug):
        raise CheckoutUnnamed("its origin names no owner/name repository")
    return slug


def _hosted_path(remote: str) -> str | None:
    """A hosted origin's path as owner/name, its `.git` aside, or None when it holds other than two
    segments: a URL's path after its host, or a scp-like origin's after its colon, so a path of one
    segment names none, however its host would read as an owner."""
    if "://" in remote:
        path = urlsplit(remote).path
    else:
        _, colon, path = remote.partition(":")
        if not colon:
            return None
    parts = path.strip("/").removesuffix(".git").split("/")
    return "/".join(parts) if len(parts) == 2 and all(parts) else None


def checkout_branch(anchor: Path, timeout: float | None = LOCAL_READ_SECONDS) -> str:
    """The branch the checkout is on, "" when it is on none (a detached head), raising
    `CheckoutUnnamed` when git cannot say."""
    out = _git(anchor, ["branch", "--show-current"], timeout)
    if out.returncode != 0:
        raise _git_refused(out, "its branch")
    return out.stdout.strip()

def _origin_slug(remote: str | None) -> str | None:
    if not remote or _local_remote(remote):
        return None
    tail = remote.removesuffix(".git").replace(":", "/").rsplit("/", 2)[-2:]
    return "/".join(tail) if len(tail) == 2 and all(tail) else None


def _local_remote(remote: str) -> bool:
    if "://" in remote:
        return urlsplit(remote).scheme == "file"
    return remote.startswith(("/", ".")) or ":" not in remote


def origin_url(anchor: Path, timeout: float | None = LOCAL_READ_SECONDS) -> str | None:
    """This checkout's origin URL, or None when it names none. A read that does not answer in time raises
    `LocalReadTimeout`, never None."""
    out = local_read(["git", "-C", str(anchor), "remote", "get-url", "origin"],
                     f"git remote get-url origin in {anchor}", timeout, capture_output=True, text=True)
    return out.stdout.strip() or None


def ssh_host(alias: str, timeout: float | None = None) -> str:
    """The host ssh connects `alias` to, as this machine's configuration resolves it: the alias
    itself when ssh cannot say, since a literal host is its own answer."""
    return ssh_host_why(alias, timeout)[0]


class HostUnresolved(subprocess.SubprocessError):
    """`ssh -G` could not name the host an alias stands for, asked by a caller that grants something on it."""


def ssh_host_why(alias: str, timeout: float | None = None, strict: bool = False) -> tuple[str, str]:
    """ssh_host's answer, and why ssh could not say when it could not. `strict` is for a caller that grants something
    on the host, where the alias is not its host's name: every way ssh fails to name it raises, `LocalReadTimeout`
    for a wait that ended and `HostUnresolved` for ssh that could not start, failed or named no host."""
    try:
        out = subprocess.run(["ssh", "-G", alias], capture_output=True, text=True,
                             timeout=timeout or LOCAL_READ_SECONDS)
    except subprocess.TimeoutExpired:
        if strict:
            raise LocalReadTimeout(f"ssh -G {alias}", timeout or LOCAL_READ_SECONDS) from None
        return alias, f"ssh -G {alias} took over {timeout or LOCAL_READ_SECONDS:g}s"
    except (OSError, subprocess.SubprocessError) as e:
        if strict:
            raise HostUnresolved(f"ssh -G {alias} could not run: {e}") from None
        return alias, f"ssh could not run: {e}"
    for line in out.stdout.splitlines():
        key, _, value = line.partition(" ")
        if key.strip() == "hostname" and value.strip() and (out.returncode == 0 or not strict):
            return value.strip(), ""
    if strict:
        raise HostUnresolved(f"ssh -G {alias} exited {out.returncode} naming no hostname")
    return alias, f"ssh -G {alias} exited {out.returncode} naming no hostname"


def github_slug(remote: str, timeout: float | None = None) -> str | None:
    """`owner/name` when remote is a GitHub repository however it is spelled, else None. The host
    is checked, an ssh alias resolved first: a path alone would take any server's `…/owner/name`
    for GitHub's (machine/internal/checkout/slug.go)."""
    return github_slug_why(remote, timeout)[0]


def github_slug_why(remote: str, timeout: float | None = None, strict: bool = False) -> tuple[str | None, str]:
    """github_slug's answer, and why it is none, naming the host but never the URL, whose userinfo
    may hold a credential. `strict` raises `LocalReadTimeout` where the ssh alias could not be resolved in time,
    never answering with the alias taken for the host."""
    remote = remote.strip()
    resolved = ""
    if "://" in remote:
        parts = urlsplit(remote)
        host, path = parts.hostname or "", parts.path
        if parts.scheme == "ssh":
            alias, (host, resolved) = host, ssh_host_why(host, timeout, strict)
    elif ":" in remote and not remote.startswith(("/", ".")):
        host, _, path = remote.partition(":")
        alias, (host, resolved) = host.rpartition("@")[2], ssh_host_why(host.rpartition("@")[2], timeout, strict)
    else:
        return None, "the remote is a local path, not a URL"
    if (host or "").lower() != "github.com":
        said = f"its host {host or '(none)'} is not github.com"
        return None, f"{said} ({resolved})" if resolved else said
    segments = path.strip("/").removesuffix(".git").split("/")
    if len(segments) == 2 and all(segments):
        return "/".join(segments), ""
    return None, "its path names no owner/name"


DEFAULT_AGENT_PORT = "9990"
# How long a server keeps an idle connection: longer than anything in front of it keeps one to
# reuse (Caddy, 2 minutes), so the client always gives a connection up first. At uvicorn's 5
# seconds a request sent as the server closed its connection was reset (#3037).
KEEP_ALIVE_SECONDS = 180
KEY_HEADER = "X-Steering-Agent-Key"
# Which workspace a local request to the agent is for, by its common root (doc 130 §4).
WORKSPACE_HEADER = "X-Steering-Workspace"


def path_header(path) -> str:
    """`path` as a header value, its filesystem bytes percent-encoded: a header carries Latin-1 at
    most, and a path is whatever bytes the filesystem allows."""
    from urllib.parse import quote_from_bytes
    return quote_from_bytes(os.fsencode(path), safe="/")


def header_path(value: str) -> str:
    """The path a `path_header` value names."""
    from urllib.parse import unquote_to_bytes
    return os.fsdecode(unquote_to_bytes(value))


def workspace_header(root) -> dict[str, str]:
    """`WORKSPACE_HEADER` naming `root`."""
    return {WORKSPACE_HEADER: path_header(root)}


def header_workspace(value: str) -> str:
    """The root a `workspace_header` names."""
    return header_path(value)


def _key_name(port) -> str:
    try:
        return str(int(str(port).strip()))   # the port the agent binds, however it was written
    except ValueError:
        return str(port)


def key_file(port) -> Path:
    """Where the agent on `port` keeps the key its worker routes admit (#1306): the config root
    is `XDG_CONFIG_HOME` when that names an absolute directory, else the owner's home, whose
    `.config` a confined worker's profile refuses to read (doc 84 §4). Where the file actually
    is, `agent_key_file` reads from the agent's record — the agent's environment and a session's
    need not agree (#2667)."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    config = Path(xdg) if xdg and os.path.isabs(xdg) else Path.home() / ".config"
    return config / "2mw2lt" / "agents" / f"{_key_name(port)}.key"


def legacy_key_file(port) -> Path:
    """Where an agent older than the record wrote its key: the owner's `.config`, whatever the
    reader's `XDG_CONFIG_HOME` names, as `key_file` resolved before it honoured it (#2667). A
    session that finds no record is reading for such an agent, so this is its fallback."""
    return Path.home() / ".config" / "2mw2lt" / "agents" / f"{_key_name(port)}.key"


def agent_key(anchor, port, budget: Budget | None = None) -> str | None:
    try:
        return agent_key_file(anchor, port, budget).read_text().strip() or None
    except OSError:
        return None


def agent_auth(anchor, port, budget: Budget | None = None) -> dict:
    """What admits this session to its agent's loopback routes: a sandboxed launch's bearer, which
    its cage holds in place of the agent's key it is denied (#10265), else the agent's key, empty
    where none is held. The agent holds a launch's bearer to that launch's own session, and keeps
    it in a file read here at each request (bearer_file, #11546). `budget` holds the key file's
    lookup to what is left of a caller's own (`agent_request`)."""
    import bearer_file
    bearer = bearer_file.bearer()
    if bearer:
        return {"Authorization": f"Bearer {bearer}"}
    return {KEY_HEADER: agent_key(anchor, port, budget) or ""}


def agent_request(anchor: Path, path: str, body: dict | None, timeout: float | None = None,
                  budget: Budget | None = None) -> urllib.request.Request | None:
    """A POST of `body` to `path`, or a GET when there is none, on the loopback of the agent
    serving this workspace, admitted by its key or the launch's bearer (`agent_auth`) and naming
    the workspace; None when neither is held, so nothing can take it. The workspace lookups here
    wait `timeout` each; under `budget`, what the budget has left (`Budget.left`, so one begun with
    none left raises `LocalReadTimeout`)."""
    import json
    import urllib.request
    port = agent_port(anchor, timeout if budget is None else budget.left("the agent's port"))
    auth = agent_auth(anchor, port, budget)
    if not any(auth.values()):
        return None
    if body is None:
        return urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="GET",
                                      headers={**auth, **workspace_header(str(anchor))})
    return urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", **auth, **workspace_header(str(anchor))})


def errno_name(why: OSError) -> str:
    """An OS error's symbolic name, which says what failed without the path or text it carries."""
    import errno
    return errno.errorcode.get(why.errno, type(why).__name__) if why.errno else type(why).__name__


# Local process reads shared by runtime identification and the advisory done snapshot.
ENV_ENTRIES = 8192
ENV_BYTES = 4 << 20


def _procargs_split(data: bytes) -> tuple[list[str], list[str] | None] | None:
    """KERN_PROCARGS2's argv and environment: argc, the executable's path, padding, argv, then the
    environment up to an empty string, then the kernel's own strings. The environment is None
    when the buffer ends before that empty string, as it does for a platform binary, whose
    environment the kernel withholds (`proc.Env` in Go)."""
    import ctypes
    if len(data) < ctypes.sizeof(ctypes.c_int):
        return None
    count = ctypes.c_int.from_buffer_copy(data[:4]).value
    if count <= 0:
        return None
    start = data.find(b"\0", 4)
    if start < 0:
        return None
    start += 1
    while start < len(data) and data[start] == 0:
        start += 1
    parts = data[start:].split(b"\0", count)
    if len(parts) <= count:
        return None
    argv = [os.fsdecode(part) for part in parts[:count]]
    env, rest = [], parts[count]
    while len(env) <= ENV_ENTRIES:
        word, found, rest = rest.partition(b"\0")
        if not found:
            return argv, None
        if not word:
            return argv, env
        env.append(os.fsdecode(word))
    return argv, None


def _procargs(data: bytes) -> list[str] | None:
    split = _procargs_split(data)
    return split[0] if split else None


def _environ(entries: list[str]) -> dict[str, str] | None:
    """Entries as a mapping, each name's first winning as getenv(3) reads it; None past the cap,
    where a truncated environment could name the wrong value."""
    if len(entries) > ENV_ENTRIES:
        return None
    out: dict[str, str] = {}
    for entry in entries:
        name, found, value = entry.partition("=")
        if found and name not in out:
            out[name] = value
    return out


def _sysctl_procargs(pid: int) -> bytes | None:
    import ctypes.util
    lib = ctypes.CDLL(ctypes.util.find_library("c"))
    lib.sysctl.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                          ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t]
    lib.sysctl.restype = ctypes.c_int
    mib = (ctypes.c_int * 3)(1, 49, pid)
    size = ctypes.c_size_t()
    if lib.sysctl(mib, 3, None, ctypes.byref(size), None, 0) or not size.value:
        return None
    buf = ctypes.create_string_buffer(size.value)
    if lib.sysctl(mib, 3, buf, ctypes.byref(size), None, 0):
        return None
    return buf.raw[:size.value]


def process_argv(pid: int) -> list[str] | None:
    """Exact argument boundaries. This module also runs in dependency-free enrollment hooks."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    try:
        if sys.platform != "darwin":
            data = Path(f"/proc/{pid}/cmdline").read_bytes()
            return [os.fsdecode(part) for part in data.split(b"\0")[:-1]] if data.endswith(b"\0") else None
        data = _sysctl_procargs(pid)
        return _procargs(data) if data else None
    except (OSError, AttributeError, ValueError):
        return None


def process_env(pid: int) -> dict[str, str] | None:
    """The environment pid was started with, or None where it cannot be read: macOS withholds a
    platform binary's, Linux a process that is not dumpable's (`proc.Env` in Go)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    try:
        if sys.platform == "darwin":
            data = _sysctl_procargs(pid)
            split = _procargs_split(data) if data else None
            return _environ(split[1]) if split and split[1] is not None else None
        with open(f"/proc/{pid}/environ", "rb") as f:
            data = f.read(ENV_BYTES + 1)
        if len(data) > ENV_BYTES:
            return None
        return _environ([os.fsdecode(w) for w in data.split(b"\0") if w])
    except (OSError, AttributeError, ValueError):
        return None


class LaunchUnplaced(OSError):
    """Why a sandboxed launch's agent did not say what it placed, with `reason` naming the check in
    fixed words and the agent's HTTP status where it answered one, for a log to keep."""

    def __init__(self, message: str, reason: str):
        super().__init__(message)
        self.reason = reason


def launch_process(timeout: float = 5.0) -> dict:
    """What this sandboxed launch's agent placed it as: its `runtime`, the `pid` of the process its
    start placed where it named one, and once it is enrolled `session` and `psession`.
    LaunchUnplaced saying why when the agent will not say."""
    import json
    import urllib.error
    import urllib.request
    import bearer_file
    try:
        bearer = bearer_file.bearer()
    except OSError as why:
        raise LaunchUnplaced(str(why), f"its bearer file could not be read ({errno_name(why)})") from None
    if not bearer:
        raise LaunchUnplaced("this session is no sandboxed launch, so no agent placed it", "it is no sandboxed launch")
    port = agent_port(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()), timeout=timeout)
    if not port.isdigit():
        raise LaunchUnplaced("a sandboxed launch's session asks its agent, and STEERING_AGENT_PORT names none",
                             "its agent's port is named nowhere")
    req = urllib.request.Request(f"http://127.0.0.1:{port}/steering/launch-process",
                                 headers={"Authorization": f"Bearer {bearer}"})

    # Loopback, never a proxy's, and never redirected: the bearer leaves for its agent alone.
    class Unredirected(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), Unredirected())
    try:
        with opener.open(req, timeout=timeout) as answered:
            said = json.loads(answered.read())
    except urllib.error.HTTPError as e:
        try:
            why = json.loads(e.read()).get("refused")
        except (OSError, ValueError, AttributeError):
            why = None
        raise LaunchUnplaced(f"its agent would not say which process it placed ({e.code}): {why or 'no reason given'}",
                             f"its agent refused to say what it placed (HTTP {e.code})") from None
    except urllib.error.URLError as e:
        cause = e.reason if isinstance(e.reason, OSError) else e
        raise LaunchUnplaced(f"its agent could not be reached: {e.reason}",
                             f"its agent could not be reached ({errno_name(cause)})") from None
    except OSError as e:
        raise LaunchUnplaced(f"its agent's answer could not be read: {e}",
                             f"its agent's answer could not be read ({errno_name(e)})") from None
    except ValueError:
        raise LaunchUnplaced("its agent named the process it placed in an answer that is not JSON",
                             "its agent's answer is not JSON") from None
    if not isinstance(said, dict):
        raise LaunchUnplaced("its agent answered without naming the runtime it placed",
                             "its agent's answer is not a JSON object")
    if not isinstance(said.get("runtime"), str) or not said["runtime"]:
        raise LaunchUnplaced("its agent answered without naming the runtime it placed",
                             "its agent's answer names no runtime")
    return said


def agent_port(anchor: Path, timeout: float | None = None) -> str:
    """The port the agent serving this workspace records, before an environment override.

    The record is per workspace because the port is: a machine running an agent for each of
    two workspaces has one of them on something other than the default, and a session that
    reads the default reaches the other workspace's agent (#1073).
    """
    named = os.environ.get("STEERING_AGENT_PORT")
    if named:
        return named
    try:
        lines = (workspace_root(anchor, timeout or LOCAL_READ_SECONDS) / ".env").read_text().splitlines()
    except OSError:
        return DEFAULT_AGENT_PORT
    return next((line.strip().split("=", 1)[1] for line in lines
                 if line.strip().startswith("STEERING_AGENT_PORT=")), DEFAULT_AGENT_PORT)


def _record_env_line(anchor: Path, name: str, value: str, timeout: float | None = None) -> Path:
    root = common_root(anchor, timeout or LOCAL_READ_SECONDS)
    env = root / ".env"
    lines = env.read_text().splitlines() if env.exists() else []
    lines = [line for line in lines if not line.strip().startswith(f"{name}=")]
    lines.append(f"{name}={value}")
    spool.write_atomic(env, "\n".join(lines) + "\n", mode=0o600)
    return env


def _port_key(port) -> str:
    """The port as the key file's name spells it, so `09991` matches `9991`."""
    try:
        return str(int(str(port).strip()))
    except ValueError:
        return str(port).strip()


def _key_file_without_record(port) -> Path:
    """Where a record-less agent's key is: its own resolution's file when something wrote it —
    an agent of this change that named no workspace, or one a session reaches on a port the
    record was not written for — else the legacy path, where agents before the record did."""
    xdg = key_file(port)
    return xdg if xdg.exists() else legacy_key_file(port)


def agent_key_file(anchor: Path, port, budget: Budget | None = None) -> Path:
    """The key file the agent serving `anchor` on `port` says it wrote, from the workspace record
    beside the port; `_key_file_without_record` otherwise — no record, as for an agent older than
    it or one that named no workspace, or a port the record was not written for, as when
    `STEERING_AGENT_PORT` points a session at a legacy agent still serving the workspace (#2667).
    Not the session's own `key_file` alone: that follows the session's `XDG_CONFIG_HOME`, where
    an agent of another environment wrote nothing (round-4 review). `budget` holds the record's
    lookup to what a caller has left (`agent_request`)."""
    try:
        # bound: a miss falls back to the key file without the record
        lines = (workspace_root(anchor, timeout=LOCAL_READ_SECONDS if budget is None
                                else budget.left("the agent's key file record")) / ".env").read_text().splitlines()
    except Exception:
        return _key_file_without_record(port)
    named = next((line.strip().split("=", 1)[1] for line in lines
                  if line.strip().startswith("STEERING_AGENT_KEY_FILE=")), "")
    served = next((line.strip().split("=", 1)[1] for line in lines
                   if line.strip().startswith("STEERING_AGENT_PORT=")), "")
    if named and served and _port_key(served) == _port_key(port):
        return Path(named)
    return _key_file_without_record(port)


def write_agent_port(anchor: Path, port: str, timeout: float | None = None) -> Path:
    return _record_env_line(anchor, "STEERING_AGENT_PORT", port, timeout)


def write_agent_key_file(anchor: Path, key_path: Path, timeout: float | None = None) -> Path:
    """Leave where the agent wrote its key, beside the port record (#2667)."""
    return _record_env_line(anchor, "STEERING_AGENT_KEY_FILE", str(key_path), timeout)
