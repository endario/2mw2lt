"""The workspaces this machine's agent serves (doc 130 §2): one owner-only JSON file per workspace
under `~/.config/2mw2lt/workspaces/`, named for its authority, written by an install or a
migration and read by the agent while it runs."""
from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import spool


# The check that fences a root holding, lying inside, or naming under another spelling, another
# registered root (stage 2 design S7): neither runs a brain, takes a launch or serves a hold until the
# nesting is gone. The agent's registry.RootNested.
ROOT_NESTED = "root-nested"


@dataclass(frozen=True)
class Member:
    """One checkout a folder's workspace serves: its path, its repository as install read it, and that
    repository's id on GitHub, which a rename does not change."""
    path: Path
    repository: str
    id: int


@dataclass(frozen=True)
class Around:
    """The folder a checkout's workspace took other repositories from, those it took, and those left out. The root
    stays the checkout (the agent's registry.Entry.Around)."""
    folder: Path
    members: tuple[Member, ...]
    skipped: tuple[str, ...] = ()


@dataclass(frozen=True)
class Entry:
    root: Path
    door: str
    capability_file: Path | None = None
    port: int | None = None
    gh_account: str | None = None
    # A folder's alone, None and empty for a checkout: the checkouts it serves, and the repositories it
    # was told to leave out (stage 2 design S1; the agent's registry.Entry).
    members: tuple[Member, ...] | None = None
    skipped: tuple[str, ...] = ()
    around: Around | None = None  # a checkout's alone
    # Set by `entries` alone: the other registered roots this one holds, lies inside or is under
    # another spelling.
    nested: tuple[Path, ...] = ()

    def took(self, path: Path) -> bool:
        """Whether this is a checkout's workspace that names `path` among what it took in, wired yet or not."""
        return self.around is not None and any(same(m.path, path) for m in self.around.members)


def directory(home: Path) -> Path:
    return home / ".config" / "2mw2lt" / "workspaces"


def parse(text: str) -> Entry:
    o = json.loads(text)
    if not isinstance(o, dict):
        raise ValueError("an entry is a JSON object")
    root, door = o.get("root"), o.get("door")
    if not isinstance(root, str) or not Path(root).is_absolute():
        raise ValueError("root is an absolute path")
    if not isinstance(door, str) or not door.startswith(("https://", "http://")):
        raise ValueError("door is a URL")
    cap, port = o.get("capability_file"), o.get("port")
    if cap is not None and (not isinstance(cap, str) or not Path(cap).is_absolute()):
        raise ValueError("capability_file is an absolute path or null")
    if port is not None and (not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535):
        raise ValueError("port is a TCP port or null")
    name = o.get("gh_account")
    if name is not None and (not isinstance(name, str) or not name.strip()):
        raise ValueError("gh_account is a nonempty login or null")
    members, skipped = _folder(o, Path(root))
    return Entry(Path(root), door.rstrip("/"), Path(cap) if cap else None, port, name, members, skipped, _around(o, Path(root)))


_OWNER_NAME = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")


def _folder(o: dict, root: Path) -> tuple[tuple[Member, ...] | None, tuple[str, ...]]:
    """A folder entry's members and skipped. A list that does not parse is no entry at all: read as a
    checkout's, the brain there would be given the whole folder."""
    if "members" not in o:
        return None, ()
    listed, skipped = o["members"], o.get("skipped")
    skipped = [] if skipped is None else skipped
    if not isinstance(listed, list) or not all(isinstance(m, dict) for m in listed):
        raise ValueError("members is a list of path, repository and id")
    if not isinstance(skipped, list) or not all(isinstance(s, str) for s in skipped):
        raise ValueError("skipped is a list of repositories")
    members, seen = [], set()
    for m in listed:
        path, repository, number = m.get("path"), m.get("repository"), m.get("id")
        if (not isinstance(path, str) or not os.path.isabs(path) or os.path.normpath(path) != path
                or root not in Path(path).parents):
            raise ValueError("a member's path is absolute and inside the root")
        if (not isinstance(repository, str) or not _OWNER_NAME.fullmatch(repository)
                or not isinstance(number, int) or isinstance(number, bool) or number <= 0 or number in seen):
            raise ValueError("a member names its repository as owner/name, by an id no other has")
        seen.add(number)
        members.append(Member(Path(path), repository, number))
    return tuple(members), tuple(skipped)


def _around(o: dict, root: Path) -> Around | None:
    """What a checkout's entry says of the folder around it. One that does not fit the root is no entry, as the agent
    reads it."""
    if "around" not in o:
        return None
    said = o["around"]
    folder = said.get("folder") if isinstance(said, dict) else None
    if "members" in o or not isinstance(folder, str) or "members" not in said:
        raise ValueError("around is a folder, its members and what was skipped, of a root that is a checkout")
    if not os.path.isabs(folder) or os.path.normpath(folder) != folder or Path(folder) not in root.parents:
        raise ValueError("around names the folder the root lies in")
    members, skipped = _folder(said, Path(folder))
    if any(m.path == root or root in m.path.parents for m in members):
        raise ValueError("a member around the root is another checkout")
    return Around(Path(folder), members, skipped)


def _listed(members: tuple[Member, ...], skipped: tuple[str, ...]) -> dict:
    return {"members": [{"path": str(m.path), "repository": m.repository, "id": m.id} for m in members],
            **({"skipped": list(skipped)} if skipped else {})}


def entries(where: Path, log: Callable[[str], None] = print) -> dict[Path, Entry]:
    """Every entry that parses, by root. A file that does not, or one naming a root or a door
    another file names, is said and left out, and the others are served regardless. A file that
    cannot be read raises, since that says nothing about whether it is still wanted."""
    found: dict[str, Entry] = {}
    # A directory that cannot be listed, or is gone, raises: that is not a registry naming nothing,
    # and the agent keeps what it serves (a registry never yet written serves nothing either way).
    files = sorted(f for f in where.iterdir() if f.suffix == ".json")
    for f in files:
        text = f.read_text()
        try:
            found[f.name] = parse(text)
        except ValueError as e:
            log(f"workspaces: {f.name} not served: {e}")
    out: dict[Path, Entry] = {}
    for name, e in found.items():
        clash = [n for n, o in found.items() if n != name and (o.root == e.root or o.door == e.door)]
        if clash:
            log(f"workspaces: {name} not served: {', '.join(clash)} names the same root or door")
            continue
        out[e.root] = e
    # Among every entry that parses, served or not: a root left out for a clash still holds its
    # workspace's tokens.
    nests = nesting([e.root for e in found.values()])
    for root, e in out.items():
        if others := nests.get(root):
            out[root] = dataclasses.replace(e, nested=tuple(others))
            log(f"workspaces: {root} fenced {ROOT_NESTED}: it nests with {', '.join(map(str, others))}, "
                "which this machine also serves")
    return out


def holds(outer: Path, inner: Path) -> bool:
    """Whether `inner` lies strictly inside `outer`, judged by the filesystem: each ancestor of
    `inner`'s resolved path is compared with `outer` by identity, so neither a link nor a case the
    volume ignores hides it. A path that is not there holds nothing to reach, and nests with none."""
    try:
        ost, ireal = os.stat(outer), inner.resolve()
        if os.path.samestat(ost, os.stat(ireal)):
            return False
    except OSError:
        return False
    for parent in ireal.parents:
        try:
            if os.path.samestat(ost, os.stat(parent)):
                return True
        except OSError:
            continue
    return False


def same(a: Path, b: Path) -> bool:
    """Whether `a` and `b` name one directory: one path once resolved, there or not, or one directory to the
    filesystem, which a case the volume ignores does not hide."""
    if a.resolve() == b.resolve():
        return True
    try:
        return os.path.samestat(os.stat(a), os.stat(b))
    except OSError:
        return False


def nesting(roots: list[Path]) -> dict[Path, list[Path]]:
    """For each of `roots` that holds, lies inside or is the same directory as another of them, those
    others, sorted (`holds`, `same`). One directory registered under two spellings is fenced as a
    nesting: `entries` finds a clash only in an identical spelling. The agent's registry.Nesting."""
    out: dict[Path, set[Path]] = {}
    unique = sorted(set(roots))
    for outer in unique:
        for inner in unique:
            if outer != inner and (holds(outer, inner) or same(outer, inner)):
                out.setdefault(outer, set()).add(inner)
                out.setdefault(inner, set()).add(outer)
    return {root: sorted(others) for root, others in out.items()}


@contextlib.contextmanager
def locked(where: Path):
    """The registry's own lock, `where/.lock`, which the Go agent takes too (registry.Locked): a check
    and the write it decides are one step to another writer holding it (#11365). A symlink planted
    there is refused."""
    where.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(where / ".lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        # `uninstall --machine` holds this lock for its whole act and removes the registry, its lock
        # among it, last: a writer that waited out that act holds a lock no other writer can see.
        try:
            same = os.path.samestat(os.fstat(fd), os.lstat(where / ".lock"))
        except FileNotFoundError:
            same = False
        if not same:
            raise Removed(f"{where} was removed while this waited for its lock: this machine was uninstalled "
                          "meanwhile; install again")
        yield
    finally:
        os.close(fd)


class Removed(OSError):
    """The registry, removed by `uninstall --machine` while a writer waited on its lock."""


def write(where: Path, authority: str, entry: Entry) -> Path:
    """The entry for `authority`, replaced whole and owner-only, under the registry's lock."""
    with locked(where):
        return _write(where, authority, entry)


def remove(where: Path, keys: Callable[[], list[str]]) -> list[str]:
    """Removes the entries `keys` names, reading them and removing them under the registry's lock, so an
    entry another writer puts under one of those keys meanwhile is judged by `keys` too. The keys it
    removed; a registry never written has none."""
    if not where.is_dir():
        return []
    with locked(where):
        gone = keys()
        for key in gone:
            (where / f"{key}.json").unlink(missing_ok=True)
        return gone


def _write(where: Path, authority: str, entry: Entry) -> Path:
    path = where / f"{authority}.json"
    doc = {"root": str(entry.root), "door": entry.door,
           "capability_file": str(entry.capability_file) if entry.capability_file else None,
           "port": entry.port, "gh_account": entry.gh_account}
    if entry.members is not None:
        doc |= _listed(entry.members, entry.skipped)
    elif entry.around is not None:
        doc["around"] = {"folder": str(entry.around.folder), **_listed(entry.around.members, entry.around.skipped)}
    spool.write_atomic(path, json.dumps(doc, indent=1) + "\n", mode=0o600)
    return path


def poke(timeout: float = 1.0) -> bool:
    """Tell this machine's agent the registry changed, so it reads it now rather than at its next
    poll (#5411). One attempt, never the cost of the install or deregistration that called it: an
    agent that is down, older than the route, or slow reads the registry at its poll all the same.
    Whether the agent accepted."""
    import sys
    import urllib.request
    here = Path(__file__).resolve().parent
    for path in (here, here / "enroll"):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    try:
        import door
        import local_workspace
        import agentjob
        job = agentjob.load(agentjob.job_path(agentjob.jobs_directory(Path.home()), agentjob.MACHINE_LABEL))
        port = str(((job or {}).get("EnvironmentVariables") or {}).get("STEERING_AGENT_PORT")
                   or agentjob.MACHINE_PORT)
        keyed = local_workspace.key_file(port)
        if not keyed.exists():
            keyed = local_workspace.legacy_key_file(port)
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/steering/sync", data=b"", method="POST",
            headers={local_workspace.KEY_HEADER: keyed.read_text().strip()})
        with door.send(req, timeout) as r:
            return r.status == 202
    except Exception:
        return False


def replace(where: Path, authority: str, entry: Entry) -> Path:
    """The entry for `authority`, and no other naming its root or its door: two would leave both served
    by neither (`entries`), as an entry an install or a join keyed by another name would. The agent's
    registry.Replace removes the same."""
    with locked(where):
        return replace_locked(where, authority, entry)


def replace_locked(where: Path, authority: str, entry: Entry) -> Path:
    """`replace`, by a caller already holding the registry's lock: a second flock from this process
    would wait on its own. The agent's registry.ReplaceLocked."""
    path = _write(where, authority, entry)
    for f in sorted(where.glob("*.json")):
        if f == path:
            continue
        try:
            other = parse(f.read_text())
        except ValueError:
            continue
        if same(other.root, entry.root) or other.door == entry.door.rstrip("/"):
            f.unlink(missing_ok=True)
    return path


def at(root: Path) -> Entry | None:
    """The registered checkout, including a cwd in one of its worktrees."""
    from local_workspace import common_root
    where = Path(os.environ.get("STEERING_AGENT_REGISTRY") or directory(Path.home()))
    if not where.exists():
        return None
    root = root.resolve()
    try:
        # bound: resolving a worktree to its common root; a miss keeps the root as given
        root = common_root(root, timeout=5).resolve()
    except (OSError, subprocess.SubprocessError):
        pass
    return entries(where).get(root)


def migrate_account(where: Path, name: str | None) -> None:
    """Backfill legacy entries before removing a job-wide pin; explicit entries stay as written."""
    if not name or not where.exists():
        return
    with locked(where):
        for path in sorted(where.glob("*.json")):
            text = path.read_text()
            try:
                parse(text)
                doc = json.loads(text)
            except ValueError as e:
                print(f"workspaces: {path.name} not migrated: {e}")
                continue
            if "gh_account" not in doc:
                spool.write_atomic(path, json.dumps({**doc, "gh_account": name}, indent=1) + "\n", mode=0o600)
