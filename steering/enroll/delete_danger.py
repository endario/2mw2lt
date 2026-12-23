"""Which paths a recursive delete never takes for being literal alone (#14547): the roots that hold more than one
thing, the system's own directories, and what belongs to another session, a harness or a person's sign-ins.
Read from the path's text, with nothing asked of this machine, so a path on another host is judged alike."""
from __future__ import annotations

import os
import re
from typing import NamedTuple

# The home directory a command on another host starts in: its name there is not known here.
REMOTE_HOME = os.path.join("/home", "~")

# A destination as ssh is given it, in one plain word.
HOST = re.compile(r"(?:[A-Za-z0-9_][A-Za-z0-9._-]*@)?[A-Za-z0-9][A-Za-z0-9._-]*", re.A)

# Each holds more than one thing, at the depth named: `*` is any one name.
_ROOTS = [tuple(p.split("/")) for p in (
    "*", "usr/local", "usr/local/*", "opt/homebrew", "opt/homebrew/*", "Library/*", "Applications/Utilities",
    "var/*", "var/folders/*", "var/folders/*/*", "var/folders/*/*/*", "Users/*", "home/*")]
# Where a disk is mounted: a person's to clear.
_MOUNTS = [tuple(p.split("/")) for p in (
    "Volumes/*", "mnt/*", "media/*", "media/*/*", "run/media/*", "run/media/*/*")]
_HOME_ROOTS = [tuple(p.split("/")) for p in (
    "Desktop", "Documents", "Downloads", "Pictures", "Movies", "Music", "Public", "Applications", "Library",
    "Library/*", ".config", ".cache", ".local", ".local/share", ".local/state")]
# A system directory, whole: what is inside one is the system's too.
_SYSTEM = [tuple(p.split("/")) for p in (
    "System", "bin", "sbin", "usr", "etc", "dev", "boot", "proc", "sys", "lib", "lib32", "lib64", "cores", "var/db",
    "Library/Keychains")]
# Sign-ins, keys, and what a harness or the agent keeps, under a home.
_KEPT = [tuple(p.split("/")) for p in (
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".netrc", ".password-store", ".steering",
    ".config/2mw2lt", ".config/gh", ".config/gcloud", ".config/git", ".config/op", ".config/devin", ".config/opencode",
    ".local/share/2mw2lt-agent", ".local/share/claude", ".local/share/devin", ".local/share/gh",
    ".local/share/keyrings", ".local/share/opencode", ".local/state/2mw2lt", ".local/state/claude", ".local/state/gh", "Library/Keychains",
    "Library/Application Support/Claude", "Library/Application Support/Codex", "Library/Application Support/ZCode",
    "Library/Application Support/Antigravity", "Library/Application Support/Devin")]
_HARNESS = re.compile(r"\.(claude|codex|zcode|gemini|antigravity|devin|opencode|2mw2lt)([-_.].*)?$", re.I)
_KEY_FILE = re.compile(r"(id_(rsa|dsa|ecdsa|ed25519)|.*\.(pem|p12|pfx|key|keychain-db))$", re.I)
_SCRATCH = re.compile(r"(claude|2mw2lt)-", re.I)


NEVER = "never"     # no person's yes opens it: what is not one thing of theirs, or cannot be made again
PERSON = "person"   # a person may allow it (documentation/steering/236)


class Danger(NamedTuple):
    why: str
    standing: str              # NEVER or PERSON, said of every danger: one added without it does not construct
    owner: str | None = None   # the directory that makes it another's: a session working inside it owns it


def named(host: str | None, path: str) -> str:
    """A path as a person names it: with its host, where that is not this machine."""
    return f"{host}:{path}" if host else path


def parts(path: str) -> tuple[str, ...]:
    """The path's names, macOS's /private aliases read as the short ones."""
    names = tuple(n for n in os.path.normpath(path).split("/") if n)
    if len(names) > 1 and names[0].lower() == "private" and names[1].lower() in ("tmp", "var", "etc"):
        names = names[1:]
    return names


def _like(names: tuple[str, ...], pattern: tuple[str, ...]) -> bool:
    """Case aside: a Mac's volume answers to either."""
    return len(names) == len(pattern) and all(p == "*" or n.lower() == p.lower() for n, p in zip(names, pattern))


def _home(names: tuple[str, ...], home: str | None) -> tuple[str, ...] | None:
    """The names below whichever home holds the path, or None."""
    own = parts(home) if home else ()
    if own and names[:len(own)] == own:
        return names[len(own):]
    if len(names) >= 2 and names[0].lower() in ("users", "home"):
        return names[2:]
    if names[:1] == ("root",):
        return names[1:]
    return names[2:] if names[:2] == ("var", "root") else None


def _under(names: tuple[str, ...], n: int) -> str:
    return "/" + "/".join(names[:n])


def another(path: str, home: str | None = None) -> Danger | None:
    """What belongs to a session, a harness or a person's sign-ins, wherever the delete runs."""
    names = parts(path)
    lower = [n.lower() for n in names]
    for i in range(len(names) - 2, -1, -1):
        if lower[i] == ".claude" and lower[i + 1] == "worktrees":
            if len(names) == i + 2:
                return Danger("it holds the sessions' worktrees", NEVER)
            return Danger("it is in a session's worktree", PERSON, _under(names, i + 3))
    if len(names) > 1 and lower[0] == "tmp" and _SCRATCH.match(names[1]):
        return (Danger("it is in the sessions' scratch", PERSON, _under(names, 3)) if len(names) > 2
                else Danger("it is in the sessions' scratch", NEVER))
    below = _home(names, home)
    if below:
        above = len(names) - len(below)
        for kept in _KEPT:
            if _like(below[:len(kept)], kept):
                return Danger("it holds sign-ins, keys or a tool's own state", NEVER, _under(names, above + len(kept)))
        if _HARNESS.match(below[0]):
            return Danger("it holds a harness's or the agent's own state", NEVER, _under(names, above + 1))
    return None


def loose(path: str) -> Danger | None:
    """What a session may delete in its own ground, and nowhere else."""
    names = parts(path)
    if any(n.lower() == ".git" for n in names):
        return Danger("it is a repository's own store", PERSON)
    return Danger("it is a key", NEVER) if names and _KEY_FILE.match(names[-1]) else None


def holds(outer: str, inner: str) -> bool:
    """Whether outer is inner or a directory above it."""
    a, b = parts(outer), parts(inner)
    return len(a) <= len(b) and all(x.lower() == y.lower() for x, y in zip(a, b))


def root(path: str, home: str | None = None) -> Danger | None:
    """What holds more than one thing, or is the system's."""
    names = parts(path)
    if not names:
        return Danger("it is the whole disk", NEVER)
    below = _home(names, home)
    if below == ():
        return Danger("it is a home directory", NEVER)
    if below is not None:
        if not any(_like(below, r) for r in _HOME_ROOTS):
            return None
        keeps = any(_like(below, kept[:len(below)]) for kept in _KEPT)
        return Danger("it holds more than one thing", NEVER if keeps else PERSON)
    if [n.lower() for n in names[:2]] != ["usr", "local"]:
        for system in _SYSTEM:
            if _like(names[:len(system)], system):
                return Danger("it is the system's", NEVER, _under(names, len(system)))
    if any(_like(names, r) for r in _MOUNTS):
        return Danger("it holds more than one thing", PERSON)
    return Danger("it holds more than one thing", NEVER) if any(_like(names, r) for r in _ROOTS) else None
