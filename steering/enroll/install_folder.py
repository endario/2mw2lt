"""Install on a folder of repositories (#11130, stage 2 design S1 and S10): one run makes one workspace of the
checkouts a parent folder holds, and the folder stays a plain folder.

`e` is install.py itself, whose transcript, sign-in, admission and wiring this uses. It is handed over rather than
imported: install.py runs as a script, so an import would be a second copy with a clock and a platform of its own.
"""
from __future__ import annotations

import dataclasses
import getpass
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import checkout_binding
import credential
import ghauth
import hooks
import install_grow
import local_workspace
import machine_workspaces
from ghauth import Repository

DEEP = 3  # how far below the folder a checkout is looked for
MOST = 100  # GitHub's page and a workspace's creation each take a hundred repositories
PASSED_OVER = ("node_modules", "vendor")
BUSY_DAYS = 90
LOCAL_SECONDS = 30
GITHUB = "https://github.com"


@dataclass(frozen=True)
class Asked:
    """What the person's command line says."""
    team: str | None = None
    gh_account: str | None = None
    invite: str | None = None
    login: str | None = None
    move_root: bool = False
    door: str | None = None
    tracks: bool = False
    name: str | None = None
    charter: str | None = None
    takes: tuple[str, ...] = ()
    skips: tuple[str, ...] = ()


@dataclass(frozen=True)
class Found:
    path: Path
    slug: str  # as its origin names it


@dataclass(frozen=True)
class Pick:
    path: Path
    fact: Repository
    names: frozenset[str]  # in lower case: GitHub's name for it now, its origin's, and the registry's

    @property
    def member(self) -> machine_workspaces.Member:
        return machine_workspaces.Member(self.path, self.fact.slug, self.fact.id)


@dataclass(frozen=True)
class Left:
    where: str
    why: str


def _account(slug: str) -> str:
    return slug.split("/")[0]


def _name(slug: str) -> str:
    return slug.split("/")[1]


def _some(count: int) -> str:
    return "1 repository" if count == 1 else f"{count} repositories"


def _shown(path: Path) -> str:
    try:
        return f"~/{path.relative_to(Path.home().resolve())}"
    except ValueError:
        return str(path)


# --- what the folder holds

def walk(folder: Path) -> tuple[list[Found], list[Left]]:
    """The checkouts up to `DEEP` below `folder`, and what is no checkout the App could read. Never into a
    checkout, a hidden directory, a dependency's or a link: what lies in one is not the person's to install here."""
    found: list[Found] = []
    left: list[Left] = []

    def look(d: Path) -> None:
        where = str(d.relative_to(folder))
        if (d / ".git").is_file():
            left.append(Left(where, "a linked worktree or a submodule, whose repository is another checkout's"))
        elif not local_workspace.own_checkout(d):
            left.append(Left(where, "its .git is no repository git can read"))
        else:
            slug, why = _origin(d)
            if slug:
                found.append(Found(d, slug))
            else:
                left.append(Left(where, why))

    def enter(d: Path, depth: int) -> None:
        try:
            entries = sorted(os.scandir(d), key=lambda entry: entry.name)
        except OSError as why:
            left.append(Left(str(d.relative_to(folder)), f"it cannot be read ({why.strerror})"))
            return
        for entry in entries:
            if entry.name.startswith(".") or entry.name in PASSED_OVER or not entry.is_dir(follow_symlinks=False):
                continue
            below = Path(entry.path)
            if os.path.lexists(below / ".git"):
                look(below)
            elif depth < DEEP:
                enter(below, depth + 1)

    enter(folder, 1)
    return found, left


def _origin(d: Path) -> tuple[str | None, str]:
    """The GitHub repository the checkout's origin names, or None and why it is left out."""
    got = local_workspace.local_read(["git", "-C", str(d), "remote", "get-url", "origin"], f"git remote get-url origin in {d}",
                                     capture_output=True, text=True, errors="replace", env={**os.environ, "LC_ALL": "C"})
    if got.returncode and "No such remote" not in got.stderr:
        said = got.stderr.strip().splitlines()
        return None, f"git could not read its remote ({said[0] if said else f'exit {got.returncode}'})"
    if got.returncode or not got.stdout.strip():
        return None, "no GitHub remote"
    try:
        slug = local_workspace.github_slug(got.stdout.strip())
    except ValueError:  # an address urlsplit cannot take apart
        slug = None
    return slug, "its remote is not on GitHub"


def pin(e, slugs: list[str], chosen: str | None, held: str | None, walked: list[Found]) -> tuple[str, dict[str, ghauth.Facts]]:
    """The GitHub login the workspace pins, and what GitHub says of every checkout `walked` to each login it could be.
    The login named, or the one a workspace here already pins; otherwise the one that can write to the most of `slugs`,
    those that may join, since the pinned person grants each."""
    may = {slug.lower() for slug in slugs}
    try:
        said, passed, active = ghauth.repositories(list(dict.fromkeys(f.slug for f in walked)))
    except ghauth.NoIdentity as why:
        raise e.Stop(str(why)) from None
    if (login := chosen or held) is not None:
        if login in passed:
            raise e.Stop(f"gh could not use {login} in this session ({passed[login]}); name another with --gh-account, or "
                         f"run the install at the Mac's screen, or {e.UNLOCK}")
        if login not in said:
            raise e.Stop(f"gh is not signed in as {login}; run `gh auth login` as it, or name one of "
                         f"{', '.join([*said, *passed])} with --gh-account")
        return login, said
    if not said:
        raise e.Stop(f"gh could not use {e._named(passed)} in this session, {e.KEYCHAIN_CLOSED}; run the install at the "
                     f"Mac's screen, or {e.UNLOCK}, then install again")
    if passed:
        e.say("github", f"passed over {e._named(passed)}")
    login = max(said, key=lambda name: (sum(isinstance(f, Repository) and f.writes for slug, f in said[name].items() if slug.lower() in may), name == active))
    if len(said) > 1:
        e.say("github", f"as {login}; --gh-account names another of {', '.join(n for n in said if n != login)}")
    return login, said


def sift(folder: Path, found: list[Found], login: str, said: dict[str, ghauth.Facts], members: tuple[machine_workspaces.Member, ...],
         takes: tuple[str, ...], skips: tuple[str, ...]) -> tuple[list[Pick], list[Left]]:
    """The checkouts that join, and each one left out with why. A member already in stays in whatever GitHub now says
    of a fork or an archive: only what is new is judged."""
    take, skip = {n.lower() for n in takes}, {n.lower() for n in skips}
    here, ids = {m.path for m in members}, {m.id: m.repository.lower() for m in members}
    picks: dict[int, Pick] = {}
    left: list[Left] = []
    # The checkout a workspace already serves comes before a second clone of it.
    for f in sorted(found, key=lambda f: (f.path not in here, f.path)):
        where, fact = str(f.path.relative_to(folder)), said[login].get(f.slug.lower())
        other = next((n for n, facts in said.items() if isinstance(o := facts.get(f.slug.lower()), Repository) and o.writes), None)
        # A member the pinned login is shown nothing of is known by what another is.
        known = fact if isinstance(fact, Repository) else said[other][f.slug.lower()] if other else None
        names = {f.slug.lower()} | ({fact.slug.lower()} if isinstance(fact, Repository) else set())
        taken = bool(names & take)
        if (f.path / ".claude").is_symlink():
            left.append(Left(where, "its .claude is a link, and install's files would be written where it leads"))
            continue
        if checkout_binding.id_at(f.path) and not local_workspace.named_served(f.path):
            left.append(Left(where, f"an install of its own was begun there: finish it, or run uninstall in {_shown(f.path)}, then install here again"))
            continue
        if known is not None and known.id in ids and known.id not in picks:
            picks[known.id] = Pick(f.path, known, frozenset({f.slug.lower(), known.slug.lower(), ids[known.id]}))
            continue
        if names & skip and not taken:
            why = f"skipped; --with {f.slug} takes it in"
        elif isinstance(fact, str):
            why = f"GitHub refuses {f.slug} to {login}: {fact}"
        elif fact is None and other is None:
            why = f"GitHub shows {login} no {f.slug}: it is gone, or another account's"
        elif fact is not None and fact.id in picks:
            why = f"a second clone of {fact.slug}, which is {picks[fact.id].path.relative_to(folder)}"
        elif fact is not None and fact.fork and not taken:
            why = f"a fork; --with {fact.slug} takes it in"
        elif fact is not None and fact.archived and not taken:
            why = f"archived on GitHub; --with {fact.slug} takes it in"
        elif fact is not None and fact.writes:
            picks[fact.id] = Pick(f.path, fact, frozenset(names))
            continue
        elif other is not None:
            why = f"only {other} can write to {f.slug}, and this workspace's GitHub account is {login}"
        else:
            why = (f"you can only read it: ask an admin of {_account(fact.slug)} to give you write access to {fact.slug} and "
                   "add it to the 2mw2lt App, then run install again")
        left.append(Left(where, why))
    return sorted(picks.values(), key=lambda p: p.path), left


def apart(e, folder: Path, found: list[Found], roots: tuple[Path, ...]) -> tuple[list[Found], list[Left]]:
    """`found` without the checkouts of other workspaces this machine serves, and those, each with whose it is."""
    def at(path: Path, places: tuple[Path, ...]) -> bool:
        return any(machine_workspaces.same(path, place) for place in places)

    others = [held for _, held in e.registered() if not at(held.root, roots)]
    kept: list[Found] = []
    left: list[Left] = []
    for f in found:
        served = local_workspace.named_served(f.path)
        whose = next((held for held in others if machine_workspaces.same(held.root, f.path)
                      or held.members is not None and machine_workspaces.holds(held.root, f.path)
                      or served and machine_workspaces.same(held.root, Path(served))), None)
        if whose is None and not (served and at(Path(served), roots)):
            # An entry that names one it does not serve is an install stopped before it wired it.
            whose = next((held for held in others if held.took(f.path)), None)
        if whose is None:
            kept.append(f)
        else:
            own = machine_workspaces.same(whose.root, f.path)
            left.append(Left(str(f.path.relative_to(folder)), f"it has a workspace of its own, {whose.door}" if own else f"it is in the workspace of {_shown(whose.root)}, {whose.door}"))
    return kept, left


def known(found: list[Found], members: tuple[machine_workspaces.Member, ...], said: dict[str, ghauth.Facts]) -> set[str]:
    """Every name a flag may give a repository here: its origin's, the registry's and GitHub's now, in lower case."""
    return {f.slug.lower() for f in found} | {m.repository.lower() for m in members} | {
        fact.slug.lower() for facts in said.values() for fact in facts.values() if isinstance(fact, Repository)}


def charter(e, picks: list[Pick], named: str | None) -> tuple[Pick, str]:
    """The repository the workspace's lanes are read from, and why it is that one."""
    if named is not None:
        for p in picks:
            if named.lower() in p.names:
                return p, "as --charter names it"
        raise e.Stop(f"--charter {named} is none of the repositories this installs: {', '.join(p.fact.slug for p in picks)}")
    if len(picks) == 1:
        return picks[0], "the only repository"
    tracked = [p for p in picks if (p.path / e.tracks_source(p.path, p.fact.slug)).exists()]
    if len(tracked) == 1:
        return tracked[0], "the only one with a tracks document"
    among = tracked or picks
    commits = {p: _commits(p.path) for p in among}
    first = max(among, key=lambda p: commits[p])  # the first by path of those that tie
    if not commits[first]:
        return first, f"the first by name: none has a commit in the last {BUSY_DAYS} days"
    return first, f"the busiest of the {len(among)}" + (" with a tracks document" if tracked else "")


def _commits(path: Path) -> int:
    """Commits of the last `BUSY_DAYS` days on the default branch, as this clone last fetched it."""
    for ref in ("refs/remotes/origin/HEAD", "HEAD"):
        done = subprocess.run(["git", "-C", str(path), "rev-list", "--count", f"--since={BUSY_DAYS}.days", ref, "--"],
                              capture_output=True, text=True, timeout=LOCAL_SECONDS)
        if done.returncode == 0:
            return int(done.stdout)
    return 0


# --- what the person approves

def label(folder: Path) -> str:
    """The folder's name as a workspace's: in lower case, a hyphen for each space."""
    return re.sub(r"[\s/]+", "-", folder.name.strip().lower())


def scope(name: str, picks: list[Pick], machine: str, into: str | None = None, team: str | None = None,
          at: str | None = None) -> str:
    """What the /device page reads the approval from (install-folder.ts): every repository by GitHub's ids, account
    by account, and the workspace they are added to where one stands, or that `--door` names by its address."""
    accounts: dict[str, list[Pick]] = {}
    for p in picks:
        accounts.setdefault(_account(p.fact.slug), []).append(p)
    of = ";".join(f"{login}:{of[0].fact.owner_id}:{'o' if of[0].fact.organization else 'u'}/"
                  + ",".join(f"{_name(p.fact.slug)}:{p.fact.id}" for p in of) for login, of in accounts.items())
    return (f"install folder {name} of {of}" + (f" into {into}" if into else "") + f" on {machine}"
            + (f" in team {team}" if team else "") + (f" at {at}" if at else ""))


def wanted(rows: list[dict] | None, p: Pick) -> bool:
    """Whether a workspace's repositories, as coordination lists them, hold this one: by GitHub's id, or by any name
    it has had here for a row that has none, as one no read has proved yet."""
    return any(r["repository_id"] == p.fact.id if r.get("repository_id") else (r.get("repository") or "").lower() in p.names
               for r in rows or [])


def removed(rows: list[dict] | None, picks: list[Pick], members: tuple[machine_workspaces.Member, ...], takes: tuple[str, ...]) -> list[Pick]:
    """The members the workspace no longer wants: removed in its settings since this folder was last installed."""
    here, take = {m.id for m in members}, {n.lower() for n in takes}
    return [p for p in picks if p.fact.id in here and not wanted(rows, p) and not p.names & take]


# --- where each repository stands on GitHub

# What waits on the person's own Install, and what coordination is still asking GitHub.
UNGRANTED = ("installation-not-granted", "installation-released", "installation-revoked", "installation-not-visible",
             "repository-not-in-installation")
UNDER_WAY = ("installation-reconciling", "installation-paced", "installation-unread", "installation-confirming",
             "requester-access-unread")


@dataclass
class Standing:
    """One GitHub account's repositories: read, not granted, still being asked, and stopped on somebody's act."""
    held: list[str] = dataclasses.field(default_factory=list)
    open: list[str] = dataclasses.field(default_factory=list)
    pending: list[str] = dataclasses.field(default_factory=list)
    told: dict[str, str] = dataclasses.field(default_factory=dict)

    def settled(self, passed: str | None) -> bool:
        return not self.pending and bool(self.held or self.told or passed)


def stand(e, console: str, picks: list[Pick], rows: list[dict]) -> dict[str, Standing]:
    out: dict[str, Standing] = {}
    for p in picks:
        s, slug = out.setdefault(_account(p.fact.slug), Standing()), p.fact.slug
        row = next((r for r in rows if wanted([r], p)), None)
        why = (row or {}).get("why") or ""
        if row is not None and row.get("state") == "held":
            s.held.append(slug)
        elif row is None or not why or why in UNGRANTED:
            s.open.append(slug)
        elif row.get("state") == "waiting" and why in UNDER_WAY:
            s.pending.append(slug)
        elif why == "installation-approved-by-another":
            s.told[slug] = (f"@{row.get('approver') or 'someone'} approved the App on {_account(slug)} and is in no team here: "
                            "the team's owner claims it in Workspace settings")
        elif said := e.withheld({"waiting": {"check": why}}, slug):
            s.told[slug] = said
        elif row.get("state") == "waiting":
            s.told[slug] = f"the App does not read {slug} yet ({why}); Workspace settings says what it waits for"
        else:
            s.told[slug] = e.claim_refused({"check": why, "request": row.get("id")}, slug, console)
    return out


def wait(e, read, passed, picks: list[Pick], asked: list[Pick], console: str) -> tuple[dict[str, Standing], dict[str, str]]:
    """Where each of `picks` stands once each account of those `asked`, which the browser opens GitHub for, has an
    answer: one of them read, stopped on somebody's act, or the account passed over in the browser. Fifteen minutes
    at most."""
    start = told = time.monotonic()
    deadline = start + e.GRANT
    opened = False
    while True:
        rows, by = read(deadline), passed()
        now = stand(e, console, asked, rows)
        unsettled = [login for login, s in now.items() if not s.settled(by.get(login))]
        if not unsettled or time.monotonic() >= deadline:
            return stand(e, console, picks, rows), by
        if not opened and any(now[login].open for login in unsettled):  # and not while GitHub has said nothing of them yet
            opened = True
            e.say("github", "grant the App in your browser, an account at a time (waiting…)")
        if time.monotonic() - told >= e.PROGRESS:
            told = time.monotonic()
            e.say("", f"waiting for {', '.join(unsettled)} on GitHub ({e.elapsed(told - start)})")
        e.sleep(e.POLL)


def tell(e, now: dict[str, Standing], passed: dict[str, str], door: str, owner: bool, signed: bool) -> int:
    """What the App reads, and for each account it does not read whole, whose act is next, which only a run that
    `signed` the person in is told. How many it reads."""
    held, of = sum(len(s.held) for s in now.values()), sum(len(s.held + s.open + s.pending) + len(s.told) for s in now.values())
    if not of:
        return 0
    e.say("github", "the App reads " + ("nothing yet" if not held else next(iter(now.values())).held[0] if of == 1
                                        else f"all {of}" if held == of else f"{held} of {of}"))
    for login, s in now.items():
        names = ", ".join(_name(slug) for slug in s.open)
        if s.open and passed.get(login) == "requested":
            e.say("", f"{login}: {names} waits for one of {login}'s owners to approve the App; send them "
                      f"{GITHUB}/organizations/{login}/settings/installations")
        elif s.open and not signed:
            e.say("", f"{login}: {names} not read yet; Workspace settings on {door} says what each waits for")
        elif s.open:
            e.say("", f"{login}: {names} not granted; " + (f"grant it in Workspace settings on {door}" if owner
                                                         else "the team's owner grants it in Workspace settings"))
        for slug, why in s.told.items():
            e.say("", why)
        if s.pending:
            e.say("", f"{login}: GitHub has yet to answer for {', '.join(_name(slug) for slug in s.pending)}")
    return held


# --- the run

def refuse_place(e, folder: Path) -> None:
    home = Path.home().resolve()
    if machine_workspaces.same(folder, home):
        raise e.Stop(f"{folder} is your home, whose .claude is Claude Code's own: run install on the folder in it that "
                     "holds your repositories")
    if home not in folder.parents:
        raise e.Stop(f"{folder} is outside your home, where the brain cannot be kept to these repositories alone; move it "
                     "under your home")
    if theirs := local_workspace.others_folder(folder, installed=False):
        if theirs.is_symlink():
            raise e.Stop(f"{theirs} is a link, and what is installed in {folder} would be written where it leads; put a file or a "
                         "directory of your own in its place, then install again")
        if theirs.parent in (folder, folder / ".claude") and theirs.is_dir() != (theirs.name == ".claude"):
            raise e.Stop(f"{theirs} is {'a directory where install writes a file' if theirs.is_dir() else 'a file where install makes a directory'}; "
                         "move it away, then install again")
        raise e.Stop(f"another login could change {theirs}, and so what is installed in {folder}; make it writable by you "
                     "alone, then install again")


# The agent's own script for a run's network (confine.go's netns, word for word): unshare opens the namespace, pasta
# joins it from beside the run, and then the cage starts in it.
_NETNS = (
    r'''log=$1; shift; s=$log.$$; mkfifo -m 600 "$s.up" "$s.on" || exit 125; '''
    r'''(read pid <"$s.up" && pasta --config-net --no-map-gw -T none -U none -t none -u none -q -D none "$pid"; '''
    r'''st=$?; if why=$(/usr/bin/printf "%s\n" "$st" 2>&1 >"$s.on"); then :; else rc=$?; echo "the run network did not answer: its status write to $s.on failed: $why (exit $rc)" >&2; fi) </dev/null >/dev/null 2>>"$log" & '''
    r'''unshare --user --map-root-user --net -- /bin/sh -c 's=$1; shift; '''
    r'''if why=$(/usr/bin/printf "%s\n" "$$" 2>&1 >"$s.up"); then :; else rc=$?; echo "the run network did not start: its pid write to $s.up failed: $why (exit $rc)" >&2; exit 125; fi; '''
    r'''read rc <"$s.on"; rm -f "$s.up" "$s.on"; '''
    r'''[ "$rc" = 0 ] || { echo "the run network did not start: pasta exited ${rc:-before it finished}: $(tail -n 1 "${s%.*}")" >&2; exit 125; }; '''
    r'''exec "$@"' sh "$s" "$@"; '''
    r'''rc=$?; { kill $!; wait $!; } 2>/dev/null; rm -f "$s.up" "$s.on"; exit $rc'''
)


def _cage_refused() -> str | None:
    """Why the cage the agent starts a folder's brain in does not start here, or None."""
    with tempfile.TemporaryDirectory() as made:
        root = os.path.realpath(made)
        # confine.go's cage of a run that is given nothing but its own directory.
        run = subprocess.Popen(["/bin/sh", "-c", _NETNS, "sh", f"{root}/pasta.log", "bwrap", "--ro-bind", "/", "/", "--tmpfs", "/home",
                                "--tmpfs", "/tmp", "--dev", "/dev", "--proc", "/proc", "--bind", root, root, "--uid", str(os.getuid()),
                                "--gid", str(os.getgid()), "--unshare-user", "--unshare-pid", "--unshare-ipc", "--new-session",
                                "--die-with-parent", "true"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               text=True, start_new_session=True)
        try:
            _, said = run.communicate(timeout=LOCAL_SECONDS)
        except subprocess.TimeoutExpired:
            os.killpg(run.pid, signal.SIGKILL)
            run.communicate()
            return f"it did not start in {LOCAL_SECONDS} seconds"
    return None if run.returncode == 0 else (said.strip().splitlines() or [f"exit {run.returncode}"])[-1]


def refuse_uncaged(e) -> None:
    """Refuse a folder on a Linux machine where the agent could not start a cage (confine.go's netns and bwrap): the
    brain there would never start. macOS brings its cage."""
    if sys.platform != "linux":
        return
    lacking = [name for name in ("bwrap", "pasta", "unshare") if shutil.which(name) is None]
    why = f"{', '.join(lacking)} not found" if lacking else None
    if why is None:
        why = _cage_refused()
    if why is not None:
        raise e.Stop(f"this machine cannot keep a folder's brain to its repositories ({why}): install bubblewrap and passt, and "
                     "let them make user namespaces, which Ubuntu refuses without an AppArmor profile for bwrap, pasta and unshare; or install one "
                     "repository, from inside it")


def refuse_stranding(e, folder: Path, authority: str, chosen: bool) -> None:
    """Refuse to take a workspace's served folder from another whose sessions are live, unless the person chose it
    (#10535)."""
    old = next((held.root for key, held in e.registered() if key == authority and not machine_workspaces.same(held.root, folder)), None)
    if old is None or chosen:
        return
    if live := e.live_sessions(e.machine_port(), old):
        raise e.Stop(f"this machine serves this workspace from {old}, where {len(live)} session{'s are' if len(live) > 1 else ' is'} "
                     f"live ({', '.join(live)}); let them end first, or run install again with --move-root, stranding them")


def install(e, folder: Path, asked: Asked) -> int:
    e.hook_python()
    console = e.platform_url()
    e.same_platform(asked.door, console)
    folder = folder.resolve()
    refuse_place(e, folder)
    if not any(machine_workspaces.same(held.root, folder) for _, held in e.registered()) and (standing := install_grow.inside(e, folder)):
        return install_grow.install(e, sys.modules[__name__], folder, standing, asked)
    refuse_uncaged(e)
    stood = {folder: e.placing(folder)}
    bound = checkout_binding.id_at(folder)
    held_as, entry = _entry(e, folder, bound)
    roots = _roots(e, folder, bound)
    members, skipped = (entry.members or (), entry.skipped) if entry else ((), ())
    e.refuse_nested(folder, "")

    found, left = walk(folder)
    walked = found
    # Read before whose each is, so one another run takes in after that is refused.
    stood.update({f.path: e.placing(f.path, folder) for f in walked})
    found, held_apart = apart(e, folder, walked, roots)
    left += held_apart
    login, said = pin(e, [f.slug for f in found], asked.gh_account, entry.gh_account if entry else None, walked)
    names = known(walked, members, said)
    for flag, named in (("--with", asked.takes), ("--skip", asked.skips), ("--charter", (asked.charter,) if asked.charter else ())):
        if missing := [n for n in named if n.lower() not in names]:
            raise e.Stop(f"{flag} {missing[0]}: {_shown(folder)} holds no checkout of it")

    door, view = _standing(e, folder, entry, bound, asked.door)
    row = view["authorities"][0] if view else None
    if view is not None:
        refuse_stranding(e, folder, e.opened(view), asked.move_root)
    skipped = tuple(dict.fromkeys(s for s in (*skipped, *asked.skips) if s.lower() not in {t.lower() for t in asked.takes}))
    picks, more = sift(folder, found, login, said, members, asked.takes, skipped)
    left += more
    new = picks
    stuck: list = []  # members the workspace no longer wants whose checkouts could not be unwired, kept for the next run
    if row is not None:
        if asked.charter:
            raise e.Stop(_CHOSEN.format(door=door))
        gone_there = removed(row.get("repositories"), picks, members, asked.takes)
        picks = [p for p in picks if p not in gone_there]
        left += [Left(str(p.path.relative_to(folder)), _removed(p)) for p in gone_there]
        skipped = _skipping(skipped, gone_there)
        new = [p for p in picks if not wanted(row.get("repositories"), p)]
        with e.writing(stood, folder):
            stuck = [p.member for p in gone_there if not _let_go(e, p.path, roots)]
    ids = {p.fact.id for p in picks}
    gone = [m for m in members if m.id not in ids]
    if row is not None:
        with e.writing(stood, folder):
            gone = [*_unwired(e, row.get("repositories"), gone, [*picks, *gone_there], roots), *stuck]
    skips = {s.lower() for s in asked.skips}
    for m in members:
        if (m in gone and m not in stuck or m.id in ids) and skips & {m.repository.lower(), *(n for p in picks if p.fact.id == m.id for n in p.names)}:
            raise e.Stop(f"--skip {m.repository}: it is in the workspace already; remove it in Workspace settings on {door}, then run "
                         "install again")
    _say_folder(e, folder, picks, new, left, gone, row is not None)
    if len(new) > MOST:
        raise e.Stop(f"{_shown(folder)} holds {len(new)} repositories, and a workspace takes {MOST} at once: install a folder "
                     "that holds fewer, or name some with --skip")
    if not picks and row is None:
        raise e.Stop(f"nothing in {_shown(folder)} can be installed" + (": why is above" if left else
                     "; clone a GitHub repository into it, or run install inside one"))
    hub = charter(e, picks, asked.charter) if row is None and picks else None
    _foldable(e, [folder, *(p.path for p in picks)])

    owner, team, token = True, None, None
    machine = f"{socket.gethostname().split('.')[0]} as {getpass.getuser()}"
    name = asked.name or label(folder)
    if re.search(r"[\s/]", name) or not name.isprintable() or not 1 <= len(name) <= 100:
        raise e.Stop(f"{name!r} names no workspace: give one of up to 100 characters without a space or a slash, with --name")
    by = asked.login is not None or asked.invite is None  # the account is the login's to decide, not an invitation's
    lanes_from = row.get("charter") if row else None
    approved: list[Pick] = []  # what the last sign-in's page listed, and so what the browser opens GitHub for

    def sign_in(of: list[Pick], into: str | None = None) -> dict:
        nonlocal token, approved
        approved = of
        if token is not None:
            e.end_session(console, token)
        at = e.door_mod.split(asked.door)[1] if asked.door and into is None else None
        token = e.sign_in(console, scope(name, of, machine, into, asked.team, at), asked.invite, asked.login or login, named=by)
        access = e.go_access(console, token)
        e.checked_login(access, asked.login or login, by)
        return access

    try:
        if row is None:
            try:
                credential.hardware_identity()
            except credential.NoCredential as why:
                raise e.Stop(str(why)) from None
            access = sign_in(picks)
            team, w, created, picks, others = _select(e, console, token, access, asked, folder, name, picks, hub, bound)
            owner, lanes_from = team.get("owner") is True, w.get("charter") or lanes_from
            refuse_stranding(e, folder, w["workspace_id"], asked.move_root)
            door, authority = e.admitted(console, token, w)
            e.say("machine", f"this machine is admitted to {authority}")
            gone_there = removed(w.get("repositories"), picks, members, asked.takes) if held_as == authority and not created else []
            with e.writing(stood, folder):
                for p in gone_there:
                    e.say("left out", f"{p.path.relative_to(folder)}: {_removed(p)}")
                    if not _let_go(e, p.path, roots):
                        stuck.append(p.member)
                if held_as == authority and not created:
                    gone = [*_unwired(e, w.get("repositories"), gone, [*picks, *gone_there], roots), *stuck]
            new = [] if created else [p for p in picks if p not in gone_there and not wanted(w.get("repositories"), p)]
            picks = [p for p in picks if p not in gone_there and p not in new]
            skipped = _skipping(skipped, [*others, *gone_there])
            if new and not owner:
                skipped, new = _owners(e, folder, name, skipped, new)
            door = _publish(e, folder, door, authority, entry, login, picks, gone, skipped, stood)
            _say_more(e, w.get("name") or name, new)  # before the page, which shows these as not in the workspace
            e.tell_browser(console, token, {"folder": name, "workspace": authority, "team": team["id"], "created": created})
        else:
            authority = e.opened(view)
            e.follow(folder, door, view)
            _say_more(e, row.get("name") or authority, new)
        if new:
            access = sign_in(new, authority)
            team, w = next(((t, w) for t in access["teams"] for w in t.get("workspaces") or []
                            if isinstance(w, dict) and w.get("workspace_id") == authority), (None, None))
            if team is None:
                raise e.Stop(f"the workspace at {door} is in no team of the account you signed in as; run install again and approve "
                             "it as the account that owns the team")
            owner = team.get("owner") is True
            new, others = _unserved(e, folder, new, team, w)
            skipped = _skipping(skipped, others)
            if new and not owner:
                skipped, new = _owners(e, folder, w.get("name") or name, skipped, new)
            if new:
                e.go_created(console, f"{credential.routes(door)}/api/v1/repositories", {"repositories": _bodies(new)}, token,
                             "add these repositories")
            e.tell_browser(console, token, {"folder": name, "workspace": authority, "team": team["id"], "created": False})
        if row is not None:
            picks = [p for p in picks if wanted(row.get("repositories"), p)]
        picks = sorted([*picks, *new], key=lambda p: p.path)
        if new or row is not None:
            door = _publish(e, folder, door, authority, entry, login, picks, gone, skipped, stood)
        e.say("hooks", "written")
        now, passed = _grants(e, console, token, door, team["id"] if team else None, authority, picks,
                              [p for p in approved if p in picks], owner)
        held = tell(e, now, passed, door, owner, token is not None)
        if token is not None and picks and not held and owner and not passed and not any(s.told for s in now.values()):
            raise e.Stop(f"GitHub has granted none of these yet: install the App from Workspace settings on {door}, then run "
                         "install again, which goes on from here")
    finally:
        if token is not None:
            e.end_session(console, token)
    e.say("brain", ("reads no repository here" if not picks else f"reads {picks[0].fact.slug if len(picks) == 1 else f'these {_some(len(picks))}'} "
                    "as GitHub grants them") + "; a session you open yourself reads whatever you can")
    machine_workspaces.poke()
    port = e.ensure_agent(folder, authority, door)
    e.say("agent", f"serving {name if row is None else row.get('name') or authority} on 127.0.0.1:{port}")
    # A charter with no checkout here has its lanes drafted where there is one.
    chart = next((p for p in picks if lanes_from and lanes_from.lower() in p.names), None)
    source = e.tracks_source(chart.path, chart.fact.slug) if chart else e.DEFAULT_TRACKS
    missing = chart is not None and not (chart.path / source).exists()
    readiness = e.wait_for_readiness(door, e._origin(door))
    print(json.dumps({"workspace": authority, "door": door, "port": port, "root": str(folder),
                      "repositories": [p.fact.slug for p in picks],
                      "waiting": [slug for s in now.values() for slug in (*s.open, *s.pending, *s.told)],
                      "charter": str(chart.path) if chart else None,
                      "tracks": source, "tracks_missing": missing, "tracks_asked": asked.tracks,
                      "readiness": readiness}))
    return 0


def _say_more(e, name: str, new: list[Pick]) -> None:
    if new:
        e.say("workspace", f"to add to {name}, on a page of their own: {', '.join(p.fact.slug for p in new)}")


_CHOSEN = "this folder's workspace stands, and --charter chooses one only as it is made: change it in Workspace settings on {door}"


def _entry(e, folder: Path, bound: str | None) -> tuple[str | None, machine_workspaces.Entry | None]:
    """This machine's registry entry for the folder and the workspace it is of. One of a folder moved since is found
    by the workspace it is bound to, and read as where it is now."""
    entries = e.registered()
    for key, held in entries:
        if machine_workspaces.same(held.root, folder):
            return key, held
    for key, held in entries:
        if key == bound and held.members is not None and not held.root.exists():
            return key, dataclasses.replace(held, root=folder, members=tuple(
                dataclasses.replace(m, path=folder / m.path.relative_to(held.root)) for m in held.members))
    return None, None


def _roots(e, folder: Path, bound: str | None) -> tuple[Path, ...]:
    """What a checkout of this folder's names it by: where it is, and where the registry had it before it moved."""
    return (folder, *(held.root for key, held in e.registered() if key == bound))


def _removed(p: Pick) -> str:
    return f"removed in Workspace settings; --with {p.fact.slug} adds it again"


def _skipping(skipped: tuple[str, ...], picks: list[Pick]) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*skipped, *(p.fact.slug for p in picks))))


def _owners(e, folder: Path, name: str, skipped: tuple[str, ...], new: list[Pick]) -> tuple[tuple[str, ...], list[Pick]]:
    """`new` left out for a person who does not own the team, said, and not asked for again."""
    for p in new:
        e.say("left out", f"{p.path.relative_to(folder)}: only the team's owner adds a repository to {name}; once they have, --with "
                          f"{p.fact.slug} takes it in here")
    return _skipping(skipped, new), []


def _bodies(picks: list[Pick]) -> list[dict]:
    return [{"repository": p.fact.slug, "repository_id": p.fact.id} for p in picks]


def _standing(e, folder: Path, entry, bound: str | None, asked: str | None) -> tuple[str | None, dict | None]:
    """The door this folder's workspace answers at and its authorities, or None where this machine is not admitted."""
    door = entry.door if entry else e.recorded_door(folder, bound) if bound else None
    view = e.authorities(door) if door else None
    if view is None:
        return door, None
    rows = view.get("authorities")
    if e.opened(view) is None or bound is not None and e.opened(view) != bound:
        raise e.Stop(f"{folder} is bound to {bound}, and its door {door} opens {e.opened(view)}; run `install.py uninstall` here, "
                     "then install again")
    if rows[0].get("repo"):
        raise e.Stop(f"{door} opens the workspace of {rows[0]['repo']} alone, not a folder's; run `install.py uninstall` here, then "
                     "install again")
    return door, view if asked is None else e.held_view(asked, door, view)


def _say_folder(e, folder: Path, picks: list[Pick], new: list[Pick], left: list[Left], gone: list, stands: bool) -> None:
    e.say("folder", f"{_shown(folder)} · {_some(len(picks))}" + ("" if not stands else f", {len(new)} new" if new else ", nothing new"))
    accounts: dict[str, list[str]] = {}
    for p in new:
        accounts.setdefault(_account(p.fact.slug), []).append(_name(p.fact.slug))
    for login, names in accounts.items():
        e.say("", f"{login.ljust(max(map(len, accounts)))}  {', '.join(names)}")
    for i, one in enumerate(left):
        e.say("" if i else "left out", f"{one.where}: {one.why}")
    for m in gone:
        e.say("", f"{m.repository} {'' if m.path.exists() else 'is no longer in the folder, and '}stays in the workspace until it is removed in "
                  "Workspace settings")


def _foldable(e, checkouts: list[Path], action: str = "install") -> None:
    """Every settings file the wiring writes into, read before anyone is asked anything."""
    for d in checkouts:
        try:
            hooks.planned_settings(d)
        except (ValueError, AttributeError, TypeError) as why:
            raise e.Stop(f"{hooks.settings_path(d)} is not settings the hooks can be {'added to' if action == 'install' else 'taken from'} "
                         f"({why}); fix it, then {action} again") from None


def _select(e, console: str, token: str, access: dict, asked: Asked, folder: Path, name: str, picks: list[Pick],
            hub: tuple[Pick, str], bound: str | None) -> tuple[dict, dict, bool, list[Pick], list[Pick]]:
    """The team and workspace this folder is, whether this run made it, its repositories, and apart from them those
    another workspace of the team serves: the workspace `--door` names, or the folder's that already wants one of them,
    which a second machine or a run stopped half way joins; otherwise a new one."""
    teams, intents = e.selectable(access, asked.team)
    if asked.door is not None:
        t, w = e.door_workspace(asked.door, teams, "", bound)
        joined = [(t, w)]
    else:
        joined = [(t, w) for t in teams for w in t.get("workspaces") or [] if isinstance(w, dict) and not w.get("repo")
                  and (e.is_uuid(bound) and w.get("workspace_id") == bound or any(wanted(w.get("repositories"), p) for p in picks))]
    if len(joined) > 1:
        raise e.Stop(f"several workspaces want repositories of {_shown(folder)}: "
                     + ", ".join(f"{w.get('name') or w['address']} ({console}/{w['address']})" for _, w in joined)
                     + "; name one with --door")
    if joined:
        t, w = joined[0]
        intent = None
    else:
        t, intent = e.installing_team(access, teams, intents, "this folder")
        w = None
    if w is not None and asked.charter:
        raise e.Stop(_CHOSEN.format(door=f"{console}/{w['address']}"))
    others: list[Pick] = []
    if t is not None:
        picks, others = _unserved(e, folder, picks, t, w)
        if not picks:
            raise e.Stop(f"other workspaces of {t['name']} serve every repository of {_shown(folder)}, so there is nothing to install")
    if w is not None:
        e.say("team", f"{t['name']}{'' if t.get('owner') else ' (you joined it)'}")
        e.say("workspace", f"{w.get('name') or w['workspace_id']} found")
        return t, w, False, picks, others
    if hub[0] not in picks:
        hub = charter(e, picks, asked.charter)
    body = {"repositories": _bodies(picks), "charter": hub[0].fact.slug}
    refused = {"folder-unserved": f"{console} does not serve folders of repositories yet; install one repository, from inside it",
               "workspace-name-taken": f"a workspace of your team is already named {name}, and wants none of these repositories; "
                                       "choose another name with --name"}
    if t is not None:
        team = t["id"]
        w = e.go_created(console, f"/api/v1/teams/{team}/workspaces", {"name": name, **body}, token, f"make {name}", refused)
    else:
        called = _account(hub[0].fact.slug)
        got = e.go_created(console, "/api/v1/teams", {"authorization": intent.get("id"), "team_name": called,
                                                      "workspace_name": name, **body}, token, "create your team", refused)
        w = got.get("workspace")
        t = {"id": got.get("id"), "name": called, "owner": True}
        e.say("team", f"{called} created (yours)")
    if not isinstance(w, dict) or not isinstance(w.get("id"), str) or not isinstance(t["id"], str):
        raise e.Stop(f"coordination made {name} and named no team or workspace id: {w}")
    e.say("workspace", f"{name} created")
    e.say("lanes", f"read from {hub[0].fact.slug}, {hub[1]}; change it in Workspace settings")
    return t, {**w, "charter": hub[0].fact.slug}, True, picks, others


def _unserved(e, folder: Path, picks: list[Pick], team: dict, mine: dict | None) -> tuple[list[Pick], list[Pick]]:
    """`picks` without those another workspace of the team serves, and those, each said: a team's repository is one
    workspace's."""
    kept: list[Pick] = []
    for p in picks:
        other = next((w for w in team.get("workspaces") or [] if isinstance(w, dict) and w is not mine
                      and ((w.get("repo") or "").lower() in p.names or wanted(w.get("repositories"), p))), None)
        if other is None:
            kept.append(p)
        else:
            e.say("left out", f"{p.path.relative_to(folder)}: {other.get('name') or other.get('repo') or other.get('address')}, another "
                              f"workspace of {team['name']}, serves it")
    return kept, [p for p in picks if p not in kept]


def _grants(e, console: str, token: str | None, door: str, team: str | None, authority: str, picks: list[Pick],
            asked: list[Pick], owner: bool) -> tuple[dict[str, Standing], dict[str, str]]:
    """Where each repository stands, once GitHub has been answered for those `asked` where the person is signed in. A
    run that signed nobody in opened no page, so it reads once, on this machine's credential, and waits for nothing."""
    def on_session(deadline: float) -> list[dict]:
        status, got = e.waited("GET", f"{console}/api/v1/teams/{team}/workspaces/{authority}/repositories", deadline, token=token)
        if status != 200 or not isinstance(got.get("repositories"), list):
            raise e.Stop(f"coordination could not say which repositories the App reads ({status}): {got.get('code') or got}; run "
                         "install again, or ask the operator if it repeats")
        return got["repositories"]

    refused: set[str] = set()

    def passed_over() -> dict[str, str]:
        try:
            status, got = e.waited("GET", f"{console}/api/install/admitted", time.monotonic() + 60, token=token)
        except e.Stop as unanswered:
            status, got = 0, {"error": str(unanswered.code)}
        if status == 200 and isinstance(got.get("passed"), dict):
            return got["passed"]
        # An older console has no such answer. Whatever else it says is told, each once, and GitHub's word alone ends the wait.
        why = f"({status or 'no answer'}): {got.get('error') or 'its answer names none this run can read'}"
        if status not in (404, 405) and why not in refused:
            refused.add(why)
            e.say("github", f"the console cannot say which accounts you leave for later {why}")
        return {}

    def on_door(deadline: float) -> list[dict]:
        status, got = e.waited("GET", f"{door}/steering/authorities", deadline)
        rows = got.get("authorities")
        if status != 200 or not isinstance(rows, list) or len(rows) != 1:
            raise e.Stop(f"the workspace's door could not say which repositories the App reads ({status}): "
                         f"{got.get('code') or got.get('error') or got}; run install again, or ask the operator if it repeats")
        return [{**r, "state": "held" if r.get("held") else "waiting"} for r in rows[0].get("repositories") or []]

    if not picks:
        return {}, {}
    if token is None or team is None:
        return stand(e, console, picks, on_door(time.monotonic() + e.GRANT)), {}
    if not owner:
        return stand(e, console, picks, on_session(time.monotonic() + e.GRANT)), {}
    return wait(e, on_session, passed_over, picks, asked, console)


def _publish(e, folder: Path, door: str, authority: str, entry, login: str, picks: list[Pick], gone: list, skipped: tuple[str, ...],
             stood: dict[Path, tuple]) -> str:
    """The folder and its checkouts wired to the workspace, and the door they are wired at. The folder goes before its
    checkouts, which name it, so a run stopped between two of them resumes on what the registry holds."""
    moved_from = e.say_moves(folder, authority, door)
    where = machine_workspaces.directory(Path.home())
    with e.writing(stood, folder, *(p.path for p in picks)):
        with machine_workspaces.locked(where):
            door = e.followed_door(where, authority, folder, door)
            e.record(folder, door, authority)
            machine_workspaces.replace_locked(where, authority, machine_workspaces.Entry(
                folder, door, entry.capability_file if entry else None, entry.port if entry else None, login,
                tuple([*(p.member for p in picks), *(m for m in gone if folder in m.path.parents)]), skipped))
        machine_workspaces.poke()
        hooks.hooks_install(folder, local=False, workspace_id=authority)
        for p in picks:
            wire(e, p.path, folder, authority)
        e.drop_moved_grants(moved_from)
    return door


def wire(e, checkout: Path, folder: Path, authority: str) -> None:
    """What the agent writes in a clone it places (`wirePlaced`), in a checkout of the person's: which folder it
    answers for, and the hook pack. Its own files are kept out of its commits."""
    e.exclude_local(checkout)
    done = subprocess.run(["git", "-C", str(checkout), "config", "--local", "steering.served", str(folder)],
                          capture_output=True, text=True, timeout=LOCAL_SECONDS)
    if done.returncode:
        raise e.Stop(f"git could not record {folder} in {checkout}: {e._said(done)}; fix that, then install again")
    hooks.hooks_install(checkout, local=False, workspace_id=authority)


class _Kept(Exception):
    """What of a checkout's wiring stays, and why."""


def unwire(e, checkout: Path) -> None:
    """What `wire` wrote, taken back; the exclusions stay, as an uninstalled checkout's do."""
    if not local_workspace.own_checkout(checkout):
        return
    if (checkout / ".claude").is_symlink():
        raise _Kept(f"{checkout / '.claude'} is a link, and what it leads to may not be install's")
    hooks.uninstall(checkout)
    hooks.launcher_path(checkout).unlink(missing_ok=True)
    done = subprocess.run(["git", "-C", str(checkout), "config", "--local", "--unset-all", "steering.served"],
                          capture_output=True, text=True, timeout=LOCAL_SECONDS)
    if done.returncode not in (0, 5):  # 5 is git's for a key that was not there
        raise _Kept(f"git could not take back what it records in {checkout}: {e._said(done)}")
    _tidy(checkout)


def _wired(checkout: Path, roots: tuple[Path, ...]) -> bool:
    """Whether the checkout is wired to the folder one of `roots` is, and not to another's that has been put in its place."""
    served = local_workspace.named_served(checkout)
    return bool(served) and any(machine_workspaces.same(Path(served), root) for root in roots)


def ended(rows: list[dict] | None, gone: list) -> list:
    """Those of `gone`, the members no pick is, that were removed in the workspace's settings."""
    held = {r.get("repository_id") or (r.get("repository") or "").lower() for r in rows or []}
    return [m for m in gone if m.id not in held and m.repository.lower() not in held]


def _unwired(e, rows: list[dict] | None, gone: list, picks: list[Pick], roots: tuple[Path, ...]) -> list:
    """`gone` without those removed in the workspace's settings, whose checkouts are unwired and said: GitHub may show
    this login nothing of one by now, so no pick says it. One that could not be unwired stays, for the next run."""
    over = ended(rows, gone)
    for m in list(over):
        # Another repository may have been cloned where it was, and is this folder's in its own right.
        if m.path in {p.path for p in picks} or not _wired(m.path, roots):
            continue
        if _release(e, m.path):
            e.say("left out", f"{m.repository}: removed in Workspace settings, so {_shown(m.path)} is unwired")
        else:
            over.remove(m)
    return [m for m in gone if m not in over]


def _let_go(e, checkout: Path, roots: tuple[Path, ...]) -> bool:
    """`_release` where the checkout is this folder's to unwire."""
    return not _wired(checkout, roots) or _release(e, checkout)


def _release(e, checkout: Path) -> bool:
    """`unwire`, and whether it was: a settings file the hooks cannot be read from is named, and stops nothing else."""
    try:
        unwire(e, checkout)
        return True
    except (_Kept, subprocess.TimeoutExpired) as why:
        e.say("hooks", f"{why}; fix that, then run uninstall on that checkout")
        return False
    except (OSError, ValueError, AttributeError, TypeError) as why:
        e.say("hooks", f"kept in {checkout}: {hooks.settings_path(checkout)} could not be read ({why}); fix it, then run "
                       "uninstall on that checkout")
        return False


def _tidy(root: Path) -> None:
    """The files an install made and left empty, and the directory that held nothing else."""
    settings = hooks.settings_path(root)
    try:
        if settings.exists() and hooks.load(settings) == {}:
            settings.unlink()
        settings.with_name(f".{settings.name}.lock").unlink(missing_ok=True)
        settings.parent.rmdir()
    except (OSError, ValueError):
        pass  # it holds something of the person's


def _named(folder: Path, *roots: Path) -> set[Path]:
    """The checkouts in `folder` wired to it, by whichever of `roots` it had when they were."""
    return {f.path for f in walk(folder)[0] if _wired(f.path, (folder, *roots))}


def installed(e, folder: Path) -> bool:
    """Whether a folder that no lookup finds still holds what an install left, for an uninstall to finish: one that
    was stopped or refused part-way has let go of the registry entry or the binding a lookup reads."""
    return Path.home().resolve() in folder.parents and _stands(e, folder)


def _stands(e, folder: Path) -> bool:
    return (checkout_binding.id_at(folder) is not None or e.moving(folder) is not None or install_grow.around(e, folder) is not None
            or any(machine_workspaces.same(held.root, folder) for _, held in e.registered()) or bool(_named(folder)))


def uninstall(e, folder: Path, machine: bool = False) -> int:
    """The folder's own wiring and every checkout that names it: the members, and any the walk finds."""
    folder = folder.resolve()
    if not _stands(e, folder):
        e.say("folder", f"{_shown(folder)} is uninstalled already")
        return 0 if not machine or e.unprovision_machine(Path.home()) else 1
    if install_grow.around(e, folder) is not None:
        if machine:
            raise e.Stop(f"{folder} gave its repositories to another checkout's workspace: run uninstall --machine in that checkout")
        return install_grow.uninstall(e, sys.modules[__name__], folder)
    _foldable(e, [folder], "uninstall")
    bound = checkout_binding.id_at(folder)
    was = next((held.root for key, held in e.registered() if key == bound), folder)
    key, entry = _entry(e, folder, bound)
    if entry is not None and was != folder:
        # Moved since: the door is this folder's to let go of once the registry says where it is.
        machine_workspaces.replace(machine_workspaces.directory(Path.home()), key, entry)
    wired = {m.path for m in entry.members or () if _wired(m.path, (folder, was))} if entry else set()
    wired |= _named(folder, was)
    code = e.uninstall(folder, machine)
    if any(machine_workspaces.same(held.root, folder) for _, held in e.registered()):
        return code  # a door could not be let go of, so the next run still needs what is wired
    unwired = [d for d in sorted(wired) if _release(e, d)]
    env = folder / ".env"
    if env.exists() and not env.read_text().strip():
        env.unlink()
    _tidy(folder)
    e.say("folder", f"{_some(len(unwired))} unwired")
    return code if len(unwired) == len(wired) else 1


def checkout_of(e, root: Path, action: str, machine: bool = False) -> bool:
    """Whether the checkout at `root` was a folder's and is no more: one moved out of its folder is unwired here,
    alone. One that still is stops the run, since the folder is what is installed."""
    served = "" if (root / checkout_binding.BINDING).exists() else local_workspace.named_served(root)
    if not served:
        return False
    if e.agentjob.root(Path.home()).resolve() in root.resolve().parents:
        raise e.Stop(f"{root} is a clone 2mw2lt made for a launch; run {action} on {served}")
    if action == "uninstall" and install_grow.leave(e, sys.modules[__name__], root, machine):
        return True
    beside = next((held for _, held in e.registered() if held.around and machine_workspaces.same(held.root, Path(served))), None)
    if beside is not None:
        raise e.Stop(f"{root} is in the workspace of {beside.root}: run {action} on {beside.around.folder}, which holds both")
    folder = next((held.root for _, held in e.registered() if held.members is not None
                   and machine_workspaces.same(held.root, Path(served)) and machine_workspaces.holds(held.root, root)), None)
    if folder is not None:
        raise e.Stop(f"{root} is part of the workspace of {folder}: run {action} on that folder"
                     + ("" if action == "install" else ", or remove this repository alone in Workspace settings and run install "
                                                       "on the folder"))
    if not _release(e, root):
        raise e.Stop(f"{root} is still wired to the workspace of {served}, as said above")
    e.say("folder", f"{root} is no longer in {served}, so it is unwired from that folder's workspace")
    return True


def refuse_inside(e, checkout: Path, anchor: Path) -> None:
    """Refuse a path inside a checkout where repositories of other origins lie: a home or a projects folder itself
    kept in git would be installed in place of what the person pointed at."""
    if machine_workspaces.same(checkout, anchor):
        return
    mine = (local_workspace.origin_slug(checkout) or "").lower()
    if others := [f for f in walk(anchor.resolve())[0] if f.slug.lower() != mine]:
        raise e.Stop(f"{anchor} holds {', '.join(f.slug for f in others[:3])}{' and more' if len(others) > 3 else ''}, and lies inside "
                     f"the checkout {checkout}, so it cannot be installed as a folder: move it out of that checkout, or run install "
                     f"on {checkout} to install that repository")
