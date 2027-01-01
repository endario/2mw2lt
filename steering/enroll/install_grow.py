"""Install on a folder that holds an installed checkout (#15536, the promotion design): the checkout's workspace takes in
the repositories beside it. Its root stays the checkout, so nothing that holds its sessions, cards, rooms or history is
written; the folder is where its other checkouts are, which the registry entry says (`around`).

`e` is install.py itself and `f` install_folder.py, handed over as install_folder.py is handed the first.
"""
from __future__ import annotations

import dataclasses
import getpass
import json
import socket
from pathlib import Path

import checkout_binding
import hooks
import local_workspace
import machine_workspaces
from ghauth import Repository
from machine_workspaces import Around, Entry


def inside(e, folder: Path) -> list[tuple[str, Entry]]:
    """The workspaces this machine serves whose roots lie in the folder."""
    return sorted(((key, held) for key, held in e.registered() if machine_workspaces.holds(folder, held.root)), key=lambda at: at[1].root)


def around(e, folder: Path) -> tuple[str, Entry] | None:
    """The workspace that took in the repositories of this folder."""
    return next(((key, held) for key, held in e.registered() if held.around and machine_workspaces.same(held.around.folder, folder)), None)


def _opens(e, door: str, each: str) -> str:
    """The workspace `door` opens on this machine's credential, or a stop that says why this machine cannot tell."""
    view, why = e.authorities_or_why(door)
    if (opens := e.opened(view) if view is not None else None) is None:
        raise e.Stop(f"this machine cannot tell which workspace --door {door} opens: {why or 'it names no one workspace'}. Give --door as it is written here: {each}")
    return opens


def _chosen(e, f, folder: Path, standing: list[tuple[str, Entry]], door: str | None) -> tuple[str, Entry]:
    """Of several, the one that took in this folder's before, or that `--door` names."""
    if len(standing) == 1:
        return standing[0]
    if before := next((at for at in standing if at[1].around and machine_workspaces.same(at[1].around.folder, folder)), None):
        return before
    each = ", ".join(f"{f._shown(held.root)} ({held.door})" for _, held in standing)
    if door is None:
        raise e.Stop(f"{f._shown(folder)} holds {len(standing)} installed checkouts, each with a workspace of its own: {each}. Name the one that takes in "
                     "the other repositories with --door; the rest stay as they are")
    named = [at for at in standing if e.door_mod.authority(at[1].door) == e.door_mod.authority(door)]
    if not named:
        opens = _opens(e, door, each)
        named = [at for at in standing if at[0] == opens]
    if not named:
        raise e.Stop(f"--door {door} is the door of none of the checkouts installed in {f._shown(folder)}: {each}")
    return named[0]


def _target(e, f, folder: Path, standing: list[tuple[str, Entry]], door: str | None) -> tuple[str, Entry, Path]:
    """The one workspace to grow, and its root as the walk names it."""
    key, held = _chosen(e, f, folder, standing, door)
    if held.members is not None:
        raise e.Stop(f"{f._shown(folder)} holds {f._shown(held.root)}, itself a folder 2mw2lt serves: run install there")
    root = held.root.resolve()
    if folder not in root.parents or not local_workspace.own_checkout(root):
        raise e.Stop(f"{held.root} is no checkout of its own in {f._shown(folder)}, so its workspace cannot take in what lies beside it")
    if held.around and not machine_workspaces.same(held.around.folder, folder):
        raise e.Stop(f"the workspace of {f._shown(root)} took in the repositories of {f._shown(held.around.folder)}: run install there")
    return key, held, root


def install(e, f, folder: Path, standing: list[tuple[str, Entry]], asked) -> int:
    key, held, root = _target(e, f, folder, standing, asked.door)
    for flag, named in (("--name", asked.name), ("--charter", asked.charter)):
        if named:
            raise e.Stop(f"{flag} is for a new workspace, and {f._shown(root)} has one: change it in Workspace settings on {held.door}")
    at_root = f"run install in {f._shown(root)} first, then here again"
    if (bound := checkout_binding.id_at(root)) != key:
        raise e.Stop(f"this machine serves {f._shown(root)} as workspace {key}, and its .claude/steering-workspace names {bound or 'none'}: {at_root}")
    view, why = e.authorities_or_why(held.door)
    if view is None:
        raise e.Stop(f"{held.door}, the door of {f._shown(root)}'s workspace, did not say what this machine may reach there ({why}): {at_root}")
    if (opened := e.opened(view)) != key:
        raise e.Stop(f"{held.door} opens {f'workspace {opened}' if opened else 'no one workspace'}, and {f._shown(root)} is in {key}: {at_root}")
    if asked.door is not None and e.door_mod.authority(asked.door) != e.door_mod.authority(held.door) \
            and (other := _opens(e, asked.door, f"{f._shown(root)} ({held.door})")) != key:
        raise e.door_refused(asked.door, "binding", f"it opens {other}, and the other repositories here go to {f._shown(root)}'s workspace, {key} at {held.door}")
    row = view["authorities"][0]
    rows = row.get("repositories") or []
    before = held.around or Around(folder, ())

    found, left = f.walk(folder)
    walked = found
    # Read before whose each is, so one another run takes in after that is refused.
    stood = {at: e.placing(at, folder) for at in (folder, *(c.path for c in walked))}
    found, apart = f.apart(e, folder, walked, (root,))
    left += apart
    login, said = f.pin(e, [c.slug for c in found], asked.gh_account, held.gh_account, walked)
    slug = next((c.slug for c in found if c.path == root), None)
    fact = said[login].get(slug.lower()) if slug else None
    if not isinstance(fact, Repository):
        raise e.Stop(f"{f._shown(root)} cannot be told to be its workspace's checkout: {_unread(root, folder, slug, fact, login, left)}; {at_root}")
    own = e.serves(view)
    # By GitHub's id: another repository may have been given the name since.
    ident = next((r.get("repository_id") for r in rows if own and (r.get("repository") or "").lower() == own.lower()), None)
    if not ident:
        raise e.Stop(f"2mw2lt has not read {own or f'the repository of {f._shown(root)}'} on GitHub yet, so nothing shows that {f._shown(root)} is still its checkout: {at_root}")
    if ident != fact.id:
        raise e.Stop(f"{f._shown(root)} is a checkout of {fact.slug}, GitHub's repository {fact.id}, and its workspace is of {own}, repository {ident}: "
                     "point its origin at that one, or uninstall it there, then run install again")
    home = f.Pick(root, fact, frozenset({slug.lower(), fact.slug.lower(), own.lower()}))
    known = f.known(walked, before.members, said)
    for flag, named in (("--with", asked.takes), ("--skip", asked.skips)):
        if missing := [n for n in named if n.lower() not in known]:
            raise e.Stop(f"{flag} {missing[0]}: {f._shown(folder)} holds no checkout of it")
    skips = {s.lower() for s in asked.skips}
    if skips & home.names:
        raise e.Stop(f"--skip {fact.slug}: it is {f._shown(root)}'s own, whose workspace this is")

    takes = {t.lower() for t in asked.takes}
    skipped = tuple(dict.fromkeys(s for s in (*before.skipped, *asked.skips) if s.lower() not in takes))
    picks, more = f.sift(folder, [c for c in found if c.path != root], login, said, before.members, asked.takes, skipped)
    left += more
    for p in [p for p in picks if p.fact.id == fact.id]:
        picks.remove(p)
        left.append(f.Left(str(p.path.relative_to(folder)), f"a second clone of {fact.slug}, which is {root.relative_to(folder)}"))
    dropped = f.removed(rows, picks, before.members, asked.takes)
    picks = [p for p in picks if p not in dropped]
    left += [f.Left(str(p.path.relative_to(folder)), f._removed(p)) for p in dropped]
    skipped = f._skipping(skipped, dropped)
    ids = {p.fact.id for p in picks}
    gone = [m for m in before.members if m.id not in ids]
    ended = f.ended(rows, gone)
    for m in before.members:
        if m not in ended and skips & {m.repository.lower(), *(n for p in picks if p.fact.id == m.id for n in p.names)}:
            raise e.Stop(f"--skip {m.repository}: it is in the workspace already; remove it in Workspace settings on {held.door}, then run "
                         "install again")
    new = [p for p in picks if not f.wanted(rows, p)]
    if len(new) > f.MOST:
        raise e.Stop(f"{f._shown(folder)} holds {len(new)} repositories, and a workspace takes {f.MOST} at once: name some with --skip")
    f._foldable(e, [folder, *(p.path for p in picks)])

    name = row.get("name") or fact.slug
    f._say_folder(e, folder, [home, *picks], new, left, gone, True)
    if not picks and not before.members:
        raise e.Stop(f"there is nothing in {f._shown(folder)} for the workspace of {f._shown(root)} to take in" + (": why is above" if left else ""))
    joining = [p for p in picks if p.fact.id not in {m.id for m in before.members}]
    if joining:
        e.say("workspace", f"{name}, which is {f._shown(root)}'s, takes in {_listed([f._name(p.fact.slug) for p in joining])}; its sessions, cards, "
                           "rooms and history stay as they are")

    console, token, team, owner = e.platform_url(), None, None, True
    try:
        if new:
            machine = f"{socket.gethostname().split('.')[0]} as {getpass.getuser()}"
            named = asked.login is not None or asked.invite is None
            token = e.sign_in(console, f.scope(f.label(folder), new, machine, key, asked.team), asked.invite, asked.login or login, named=named)
            access = e.go_access(console, token)
            e.checked_login(access, asked.login or login, named)
            team, w = next(((t, w) for t in access["teams"] for w in t.get("workspaces") or []
                            if isinstance(w, dict) and w.get("workspace_id") == key), (None, None))
            if team is None:
                raise e.Stop(f"the workspace at {held.door} is in no team of the account you signed in as; run install again and approve it as "
                             "the account that owns the team")
            owner = team.get("owner") is True
            asking = new
            _joined(e, f, console, folder, root, held, team, w, new)
            new, others = f._unserved(e, folder, new, team, w)
            skipped = f._skipping(skipped, others)
            if new and not owner:
                skipped, new = f._owners(e, folder, name, skipped, new)
            if new:
                e.go_created(console, f"{e.credential.routes(held.door)}/api/v1/repositories", {"repositories": f._bodies(new)}, token,
                             "add these repositories")
            e.tell_browser(console, token, {"folder": f.label(folder), "workspace": key, "team": team["id"], "created": False})
            picks = [p for p in picks if p not in asking or p in new]
        # Nothing on this machine is written before the platform has the repositories.
        e.follow(root, held.door, view)
        door = _publish(e, f, folder, root, key, held, asked.gh_account, rows, picks, dropped, gone, skipped, stood)
        e.say("hooks", "written")
        now, passed = f._grants(e, console, token, door, team["id"] if team else None, key, picks, new, owner)
        f.tell(e, now, passed, door, owner, token is not None)
    finally:
        if token is not None:
            e.end_session(console, token)
    machine_workspaces.poke()
    port = e.ensure_agent(root, key, door)
    e.say("agent", f"serving {name} on 127.0.0.1:{port}")
    can = e.reads_beside(port, held.root)
    e.say("brain", f"reads {fact.slug}; from its next start it may read those of these GitHub grants too" if can is True
          else f"is given {fact.slug} alone: {f._shown(folder)} is outside your home, where nothing keeps it from the files beside it" if can is False
          else f"reads {fact.slug}; whether it can read these too is not known: {can}")
    e.say("", "only Claude's is kept to that: another's, or a session you open yourself, reads whatever you can")
    e.say("", "a worker starts in any of them")
    readiness = e.wait_for_readiness(door, e._origin(door))
    print(json.dumps({"workspace": key, "door": door, "port": port, "root": str(root), "folder": str(folder),
                      "repositories": [p.fact.slug for p in (home, *picks)],
                      "waiting": [s for at in now.values() for s in (*at.open, *at.pending, *at.told)], "readiness": readiness}))
    return 0


def _joined(e, f, console: str, folder: Path, root: Path, held: Entry, team: dict, mine: dict, new: list) -> None:
    """Stop where a folder's workspace of the team, made on another machine, has some of these already: the person may take the two
    for one, and nothing joins them. Only what is new is looked for: a repository two workspaces of the team already share is this
    one's too, and the platform lets that stand."""
    for other in team.get("workspaces") or []:
        if isinstance(other, dict) and other is not mine and not other.get("repo") and (its := [p.fact.slug for p in new if f.wanted(other.get("repositories"), p)]):
            raise e.Stop(f"{other.get('name') or other['address']} ({console}/{other['address']}), a folder's workspace of {team['name']}, has {_listed(its)} already, and "
                         f"{f._shown(root)} has a workspace of its own, {held.door}: joining two is not built. To leave them apart, run install again with "
                         + " ".join(f"--skip {slug}" for slug in its))


def _unread(root: Path, folder: Path, slug: str | None, fact: object, login: str, left: list) -> str:
    """Why GitHub's word on the root's repository is not known."""
    if slug is None:
        return next((l.why for l in left if l.where == str(root.relative_to(folder))), "it lies deeper than install looks, or in a folder it passes over")
    return f"GitHub refuses {slug} to {login}: {fact}" if fact else f"GitHub shows {login} no {slug}: it is gone, or another account's"


def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _publish(e, f, folder: Path, root: Path, key: str, held: Entry, login: str | None, rows: list[dict], picks: list, dropped: list, gone: list,
             skipped: tuple[str, ...], stood: dict[Path, tuple]) -> str:
    """The entry first, then the checkouts, then the folder: a run stopped between two of them resumes on the entry, and
    the folder's own file leads nowhere until the entry names the folder. What the workspace no longer wants is unwired
    under the registry's lock, once the entry is found as this run read it: another run may have taken it in again."""
    where = machine_workspaces.directory(Path.home())
    with e.writing(stood, folder, *(p.path for p in picks)):
        # The person may have taken a while to approve.
        f.refuse_place(e, folder)
        with machine_workspaces.locked(where):
            now = next((other for at, other in e.registered() if at == key), None)
            if now is None or not machine_workspaces.same(now.root, root) or now.around != held.around:
                raise e.Stop(f"{f._shown(root)} was {'uninstalled' if now is None else 'installed again'} while this ran, so nothing here was wired: run install again")
            stuck = [p.member for p in dropped if not f._let_go(e, p.path, (root,))]
            gone = [*f._unwired(e, rows, gone, [*picks, *dropped], (root,)), *stuck]
            door = e.followed_door(where, key, root, now.door)
            machine_workspaces.replace_locked(where, key, dataclasses.replace(
                now, door=door, gh_account=login or now.gh_account, nested=(),
                around=Around(folder, tuple([*(p.member for p in picks), *(m for m in gone if folder in m.path.parents)]), skipped)))
        machine_workspaces.poke()
        for p in picks:
            f.wire(e, p.path, root, key)
        checkout_binding.bind(folder, key)
        hooks.hooks_install(folder, local=False, workspace_id=key)
    return door


def _beside(f, held: Entry) -> list[Path]:
    """The checkouts wired to the workspace of `held`, but its own."""
    root, folder = held.root.resolve(), held.around.folder
    at = {m.path for m in held.around.members} | ({c.path for c in f.walk(folder)[0]} if folder.is_dir() else set())
    return [path for path in sorted(at) if path != root and f._wired(path, (root,))]


def _ready(e, f, held: Entry, *also: Path) -> None:
    """Refuse an uninstall before it takes anything, where what it would take is not this login's alone or cannot be read."""
    folder = held.around.folder
    if folder.is_dir() and (theirs := local_workspace.others_folder(folder, installed=False)):
        raise e.Stop(f"{theirs} is a link, or another login could change it, so what uninstall would take from {f._shown(folder)} may not be "
                     "install's: put it right, then uninstall again")
    f._foldable(e, [*([folder] if folder.is_dir() else []), *_beside(f, held), *also], "uninstall")


def _let_go_of(e, f, held: Entry) -> bool:
    """The folder and the checkouts beside the root unwired, and whether all were."""
    folder, done = held.around.folder, True
    for path in _beside(f, held):
        done = f._release(e, path) and done
    if not folder.is_dir():
        return done
    try:
        hooks.uninstall(folder)
        hooks.launcher_path(folder).unlink(missing_ok=True)
    except (OSError, ValueError, AttributeError, TypeError) as why:
        e.say("hooks", f"kept in {folder}: {hooks.settings_path(folder)} could not be read ({why}); fix it, then run uninstall again")
        return False
    (folder / checkout_binding.BINDING).unlink(missing_ok=True)
    f._tidy(folder)
    return done


def uninstall(e, f, folder: Path) -> int:
    """The folder and the repositories it gave the workspace, whose own checkout goes on."""
    where = machine_workspaces.directory(Path.home())
    with machine_workspaces.locked(where):
        key, held = around(e, folder)
        _ready(e, f, held)
        done = _let_go_of(e, f, held)
        if done:
            machine_workspaces.replace_locked(where, key, dataclasses.replace(held, around=None, nested=()))
    machine_workspaces.poke()
    e.say("folder", f"{f._shown(folder)} is unwired; {f._shown(held.root)} and its workspace go on, and what it took in stays in the workspace until "
                    f"it is removed in Workspace settings on {held.door}")
    return 0 if done else 1


def uninstall_root(e, f, root: Path, held: Entry, machine: bool) -> int:
    """What the checkout's workspace took in, and then the checkout: its entry is what the next run finds the others by."""
    if machine and e.machine_uninstaller(Path.home()) is None:
        e.say("machine", "nothing was removed from this checkout or this machine")
        return 1
    for record in (root / checkout_binding.BINDING, root / ".env"):
        e.read_record(record)
    e.moving(root)
    _ready(e, f, held, root)
    if not _let_go_of(e, f, held):
        return 1
    code = e.uninstall(root, machine)
    if any(machine_workspaces.same(other.root, root) for _, other in e.registered()):
        e.say("folder", f"{f._shown(root)} is still installed, and what its workspace took in from {f._shown(held.around.folder)} is unwired: run uninstall "
                        "again, or install on that folder to wire it back")
    return code


def leave(e, f, root: Path, machine: bool) -> bool:
    """Whether the checkout at `root` was one a workspace took in, and is unwired from it."""
    served = local_workspace.named_served(root)
    found = next(((key, held) for key, held in e.registered() if served and held.around and machine_workspaces.same(held.root, Path(served))), None)
    if found is None:
        return False
    key, held = found
    if machine:
        raise e.Stop(f"{root} is in the workspace of {held.root}: run uninstall --machine in that checkout, which takes them all")
    if not f._release(e, root):
        raise e.Stop(f"{root} is still wired to the workspace of {held.root}, as said above")
    where = machine_workspaces.directory(Path.home())
    with machine_workspaces.locked(where):
        now = next((o for k, o in e.registered() if k == key and o.around), None)
        if now is not None:
            members = tuple(m for m in now.around.members if m.path != root.resolve())
            machine_workspaces.replace_locked(where, key, dataclasses.replace(now, nested=(), around=dataclasses.replace(now.around, members=members)))
    machine_workspaces.poke()
    e.say("folder", f"{f._shown(root)} is unwired; its repository stays in the workspace until it is removed in Workspace settings on {held.door}")
    return True
