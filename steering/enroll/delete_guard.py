#!/usr/bin/env python3
"""Refuse a recursive delete that is dangerous (#3909, #14547).

A PreToolUse hook on the shell tool, for Claude Code, Codex and Devin alike. It finds every recursive
delete in the command (`rm -r`, `find -delete` or `-exec rm -r`, `rsync --delete`), resolves each
target as the shell would (`..`, symlinked parents, a variable that is empty, a glob), and judges it.
Inside the session's own ground, its working tree and its scratch, a delete passes. Outside it one passes
when its target is literal and specific, and is not a root holding more than one thing, another session's,
a checkout, a sign-in or a tool's own state (`delete_danger`). A target it cannot resolve, such as a command
substitution, is refused. What ssh runs is judged by the same rules as another host's, with nothing read here.
Whether a path there is a checkout cannot be read, so one whose name does not settle it passes only behind the
check the refusal gives. One danger to one path may be a person's to allow: their yes, asked for with
`delete_ask.py` and kept by coordination, is spent here and lets that delete run once (documentation/steering/236).
Anything else, including its own failure, lets the call through: the harness's own warnings stay the
other line of defence.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import python_floor  # noqa: E402
python_floor.hook(blocking=True)  # PreToolUse: an exit 2 refuses the tool call

import collections
import glob
import itertools
import json
import os
import re
import shlex
import subprocess
import tempfile
import time
from typing import Iterator, NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import app_hook  # noqa: E402
import delete_danger  # noqa: E402
from shell_words import (ASSIGNMENT, KEPT, MARKS, OPAQUE, QUOTED, SHELLS, VARIABLE, Unresolvable, assigned as _assigned,  # noqa: E402
                         command_name as _command_name, expand as _expand, segments as _segments,
                         glob_of, heredoc_scripts, mark_quoted, plain, readings, shell_script as _shell_script, unglobbed)

GLOB = re.compile(r"[*?[]")
# What makes a glob match more than it does by itself: an option the command names, zsh's `***`, or its
# `(D)` after it.
_WIDENED = re.compile(r"dot_?glob|glob_?dots|glob_?star|\*{3}|[*?\]]\([^)]*D", re.I)

# This process's start, from which the hook's reads share the budget it is registered with (local_workspace.Budget):
# python_floor's, taken before this module's own imports, so they count against the hook's timeout.
_STARTED = python_floor.STARTED
_hook = False        # set by main(): the budget binds a hook, not a caller that imports the guard
_budget = None
_unread: list[str] = []   # why the worktree's root was not read, said in the refusal it causes

# ssh's options that take a value, so the host is the first word that is neither.
_SSH_VALUED = "BbcDEeFIiJLlmOoPpQRSWw"
# The options known to leave the destination as the command names it, before one a person may allow a delete on.
_SSH_PLAIN = re.compile(r"-[46ACnqTtvx]+")
_SSH_SET = re.compile(r"(BatchMode|ConnectTimeout|ConnectionAttempts|LogLevel|ServerAliveCountMax|ServerAliveInterval)[= ][\w ]+", re.I)
# What runs the command its words go on to name.
_WRAPPERS = {"sudo", "doas", "env", "command", "builtin", "exec", "nice", "nohup", "time", "timeout", "xargs", "caffeinate"}
# What a script the guard cannot read would hold if it deleted: a command that does, or an escape but the plainest.
_MAY_DELETE = re.compile(r"(?:\b|\\[a-z])(?:rm|find|rsync)\b|\\[^nrt\\'\"]")
_JOINED = re.compile(r"\\\\(?:\\n)?|\\?['\"]")  # what the shell takes out from between the letters it joins
_OPTION = re.compile(r"(?:^|\s|\\[nrt]|\$\{?\w+\}?)[-\\]")  # where a word, or one the shell splits from it, starts as an option may
_VARIABLE = re.compile(r"\$(?:(\w+)|\{(\w+)[^}]*\})")
_FIND_VALUED = {"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex", "-iregex", "-lname", "-ilname", "-newer", "-anewer",
                "-cnewer", "-samefile", "-user", "-group", "-perm", "-size", "-type", "-maxdepth", "-mindepth", "-mtime", "-mmin", "-printf"}
_OPENERS = {"do", "then", "else", "elif", "if", "while", "until", "{", "!"}
# How long one command's targets are looked through, together, inside the hook's own timeout.
_LOOK_SECONDS = 1.5
_BRACES = re.compile(r"\{([^{}]*,[^{}]*)\}")
# What the refusal of another host's directory asks for: that host's own look for a checkout, then the delete.
_CHECKED = re.compile(r"""(\[ -z "\$\(find (~/'[^']+'|'/[^']+'|~?/[\w@%+=:,./~-]*) -name \.git -print -quit\)" \] && rm -rf )\2(?=[\s;&|]|$)""")
_LOOKED = "\x03"  # what stands before a delete's path when that look decides whether the delete runs


def _mark_looked(script: str) -> str:
    """The script with the path of each delete its own look guards marked. The look decides only where it starts a
    command: as another's words it is not made, and after `||` the delete can run without it."""
    script = script.replace(_LOOKED, "")

    def mark(match: re.Match) -> str:
        before = script[:match.start()]
        kept = before.rstrip()
        starts = not kept or kept.endswith((";", "&&")) or "\n" in before[len(kept):]
        # A line's end may have become a `;` here, and after `||` or a backslash it ends no command.
        starts = starts and not kept.rstrip("; \t\n").endswith(("|", "\\"))
        return match.group(1) + (_LOOKED if starts else "") + match.group(2)

    return _CHECKED.sub(mark, script)


class Target(NamedTuple):
    word: str           # as written
    path: Path          # what the delete reaches, or the directory a glob expands in
    is_glob: bool
    remote: bool        # on the host ssh reaches
    flaw: str | None    # why the target is not literal and specific
    pattern: str = ""   # a glob as the shell expands it
    checked: bool = False  # its own host looks for a checkout there first
    host: str | None = None  # the destination, where the command names it in one plain word


def _resolve(target: str, cwd: Path, literal: bool = False) -> tuple[Path, bool]:
    """The path a delete reaches, and whether it is the directory a glob expands in."""
    match = None if literal else GLOB.search(target)
    if match:
        head = target[: match.start()]
        target = head[: head.rfind("/") + 1] if "/" in head else "."
    full = os.path.join(str(cwd), plain(target))
    name = os.path.basename(full)
    # A trailing slash, `.` or `..` reaches through to the directory itself. Otherwise the parent
    # is followed as the kernel follows it, symlinks and `..` alike, and a symlink as the last
    # component is what rm removes, not what it points at.
    if name in ("", ".", ".."):
        return Path(os.path.realpath(full)), bool(match)
    return Path(os.path.realpath(os.path.dirname(full))) / name, bool(match)


def _rm_targets(args: list[str]) -> list[str] | None:
    recursive, targets, options = False, [], True
    for arg in args:
        if options and arg == "--":
            options = False
        elif options and arg.startswith("--"):
            recursive |= arg in ("--recursive", "--dir")
        elif options and arg.startswith("-") and len(arg) > 1:
            recursive |= "r" in arg[1:] or "R" in arg[1:]
        else:
            targets.append(arg)
    return targets if recursive else None


def _find_targets(args: list[str]) -> list[str] | None:
    starts = []
    while args and args[0] in ("-H", "-L", "-P"):
        args = args[1:]
    for arg in args:
        if arg.startswith(("-", "(", "!")) or arg in ("(", ")", "!"):
            break
        starts.append(arg)
    deletes = "-delete" in args
    for i, arg in enumerate(args):
        if arg in ("-exec", "-execdir", "-ok", "-okdir") and i + 1 < len(args) and args[i + 1] == "rm":
            deletes |= _rm_targets(args[i + 2:]) is not None
    return (starts or ["."]) if deletes else None


def _rsync_targets(args: list[str]) -> list[str] | None:
    if not any(arg.startswith("--delete") for arg in args):
        return None
    plain = [arg for arg in args if not arg.startswith("-")]
    if len(plain) < 2 or re.match(r"^[^/]*:", plain[-1]):
        return []
    return [plain[-1].rstrip("/") + "/"]  # rsync fills what a link there points at


HANDLERS = {"rm": _rm_targets, "find": _find_targets, "rsync": _rsync_targets}


def _ssh_words(args: list[str]) -> list[str]:
    """What ssh runs on the host: every word after it, which it joins with spaces."""
    i = 0
    while i < len(args) and args[i].startswith("-") and len(args[i]) > 1:
        i += 2 if len(args[i]) == 2 and args[i][1] in _SSH_VALUED else 1
    return args[i + 1:]


def _ssh_host(args: list[str]) -> str | None:
    """The destination ssh is given, where nothing on the command could lead elsewhere."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-o":
            i += 1
            given = args[i] if i < len(args) else ""
        elif args[i].startswith("-o"):
            given = args[i][2:]
        else:
            given = None
        if not (_SSH_SET.fullmatch(given) if given is not None else _SSH_PLAIN.fullmatch(args[i])):
            return None
        i += 1
    after = args[i + 1:i + 2]
    # ssh reads options after the destination too.
    if i == len(args) or after and after[0].startswith("-") or not delete_danger.HOST.fullmatch(args[i]):
        return None
    return args[i]


def _may_delete(script: str) -> bool:
    """Whether a script held in `$'…'`, as written, may delete once the shell reads it. One with an escape and an
    expansion may put the command's name together from parts."""
    return bool(_MAY_DELETE.search(script) or _MAY_DELETE.search(_JOINED.sub("", script))
                or "\\" in script and re.search(r"[$`]", script))


def _undecided(name: str, args: list[str], written: list[str] | None) -> bool:
    """Whether a `$'…'` among a deleting command's words may be more than a value: an option, or what find runs."""
    if name == "find":
        value = False
        for arg in args:
            if OPAQUE in arg and not value:
                return True
            value = not value and arg in _FIND_VALUED
        return False
    return written is None and any(OPAQUE in arg and _OPTION.search(plain(arg)) for arg in args)


def _braces(word: str) -> list[str]:
    """The words a brace list gives."""
    match = _BRACES.search(word.replace("${", "\0\0"))
    if not match:
        return [word]
    return [one for part in match.group(1).split(",")
            for one in _braces(word[:match.start()] + part + word[match.end():])]


def _names_in(word: str) -> list[str]:
    return [m.group(1) or m.group(3) for m in VARIABLE.finditer(word)]


def _hollow(word: str, env: dict[str, str | None], hollow: set[str]) -> bool:
    """Whether a variable the word names, with no default of its own, is empty or was made from an empty one."""
    return any((name := m.group(1) or m.group(3)) in hollow or m.group(2) is None and env.get(name, "") == ""
               for m in VARIABLE.finditer(word))


class _Reader:
    """One script's recursive deletes, in order, with the directory and variables each would run with."""

    def __init__(self, cwd: Path, env: dict[str, str | None], remote: bool = False, fed: bool = False,
                 host: str | None = None):
        self.cwd, self.env, self.remote, self.host = cwd, dict(env), remote, host
        self.fed = fed  # xargs appends words to its commands
        self.home = delete_danger.REMOTE_HOME if remote else None
        self.hollow: set[str] = set()
        self.opaque: dict[str, str] = {}  # the variables a `$'…'` is part of, as written
        self.lost = False  # whether a `$'…'` named the directory the script moved to
        self.loops: dict[str, list[str | None]] = {}
        self.given: _Reader | None = None  # what the command being read is run with, where it is given variables of its own

    def _copy(self) -> _Reader:
        inner = _Reader(self.cwd, self.env, self.remote, host=self.host)
        inner.hollow, inner.loops, inner.opaque, inner.lost = set(self.hollow), dict(self.loops), dict(self.opaque), self.lost
        return inner

    def _shown(self, word: str) -> str:
        """The word with each variable a `$'…'` is part of written out, so the word is read as holding one."""
        def shown(match: re.Match) -> str:
            text = self.opaque.get(match[1] or match[2])
            return text if text is not None else match[0][:2] + self._shown(match[0][2:])
        return _VARIABLE.sub(shown, word)

    def _nested(self, script: str) -> list[Target]:
        inner = (self.given or self)._copy()
        return inner.read(plain(_mark_looked(script) if self.remote else script))

    def _over_ssh(self, script: str, fed: bool = False, host: str | None = None) -> list[Target]:
        """script as this shell hands it on: a `$` it expands itself is still marked, so no check of its own passes
        for the host's."""
        there = delete_danger.REMOTE_HOME
        inner = _Reader(Path(there), {"HOME": there}, remote=True, fed=fed, host=host)
        return inner.read(_mark_looked(unglobbed(script)).replace(QUOTED, "").replace(OPAQUE, ""))

    def _assign(self, name: str, value: str) -> None:
        empty = _hollow(value, self.env, self.hollow)
        if self.remote and any(n not in self.env for n in _names_in(value)):
            self.env[name] = None
        else:
            self.env[name] = _assigned(value, self.env, self.home)
        self.opaque.pop(name, None)
        if OPAQUE in value:
            self.env[name], self.opaque[name] = None, value
        self.loops.pop(name, None)
        (self.hollow.add if empty else self.hollow.discard)(name)

    def _loop(self, name: str, words: list[str]) -> None:
        values: list[str | None] = []
        for word in words:
            try:
                made = [unglobbed(one) for one in self._words(word, self.env)]  # the shell globs what the variable gives
            except Unresolvable:
                made = [None]
            # What an empty variable is part of, or one unset here that the command may set, is not known.
            if _hollow(word, self.env, self.hollow) and (made or any(n not in self.env for n in _names_in(word))):
                made = [None]
            values.extend(made)
        if any(OPAQUE in word for word in words):
            self.opaque[name] = " ".join(words)
        elif values:
            self.opaque.pop(name, None)
        if values:  # over nothing, the loop leaves the variable as it was
            self.loops[name] = values

    def _words(self, word: str, env: dict[str, str | None]) -> list[str]:
        """What the shell makes of a word: its brace list, its variables, and the split of any not in quotes."""
        if OPAQUE in word or self.remote and any(n not in env for n in _names_in(word)):
            raise Unresolvable(plain(word))
        made: list[str] = []
        for one in _braces(word):
            if "$" not in one.replace(QUOTED + "$", ""):
                made.append(_expand(one.replace(QUOTED, ""), env, self.home))
                continue
            if "IFS" in env:
                raise Unresolvable(f"{plain(word)}, split by an IFS the command sets")
            kept = re.sub(r"\s", KEPT, one)
            made.extend(field.replace(KEPT, " ") for field in _expand(kept, env, self.home).split())
        return made

    def _target(self, word: str) -> Iterator[Target]:
        checked, word = word.startswith(_LOOKED), word.replace(_LOOKED, "")
        looped = [n for n in dict.fromkeys(_names_in(word)) if n in self.loops]
        for values in itertools.product(*(self.loops[n] for n in looped)):
            env = {**self.env, **dict(zip(looped, values))}
            empty = _hollow(word, env, self.hollow - set(looped))
            made = [path for path in self._words(word, env) if path]
            word_ = plain(word)
            if not made and empty:
                raise Unresolvable(f"{word_}, which is empty or set only as the command runs")
            for path in made:
                if self.lost and not path.startswith(("/", "~")):
                    raise Unresolvable(f"{word_}, in a directory named by `$'…'`")
                if path.startswith("~") and not path.startswith("~/"):
                    raise Unresolvable(word_)
                flaw = ("a variable in it is empty or unset" if empty else
                        "it is a glob" if GLOB.search(path) else
                        "it climbs with `..`" if ".." in path.split("/") else None)
                if self.remote:
                    yield Target(word_, Path(os.path.normpath(os.path.join(self.cwd, plain(path)))), False, True, flaw,
                                 checked=checked, host=self.host)
                else:
                    resolved, is_glob = _resolve(path, self.cwd)
                    yield Target(word_, resolved, is_glob, False, flaw,
                                 os.path.join(glob.escape(str(self.cwd)), glob_of(path)) if is_glob else "")

    def read(self, command: str) -> list[Target]:
        found: list[Target] = []
        # A here-document is words unless a shell or ssh reads it as its script: a commit message that
        # describes a delete is not one.
        command, scripts = heredoc_scripts(command)
        for script, over_ssh, expanded in scripts:
            script = script.replace("$", QUOTED + "$") if expanded else script
            found.extend(self._over_ssh(script) if over_ssh else self._nested(script))
        for marked in _segments(mark_quoted(command), marked=True):
            marked = [self._shown(word) for word in marked]
            words = [plain(word) for word in marked]
            given = self._copy()
            while words and (words[0] in _OPENERS or ASSIGNMENT.match(marked[0])):
                if ASSIGNMENT.match(marked[0]):
                    mark = given._shown(marked[0])
                    given._assign(*ASSIGNMENT.match(mark if OPAQUE in mark else words[0]).groups())
                words, marked = words[1:], marked[1:]
            if not words:
                self.env, self.hollow, self.loops, self.opaque = given.env, given.hollow, given.loops, given.opaque
                continue
            # Variables given to one command are its own: this shell has expanded its words without them.
            self.given = given
            if words[0] == "export":
                for word, mark in zip(words[1:], marked[1:]):
                    mark = self._shown(mark)
                    if match := ASSIGNMENT.match(mark if OPAQUE in mark else word):
                        self._assign(*match.groups())
                continue
            if words[0] == "for" and words[2:3] == ["in"]:
                self._loop(words[1], marked[3:])
                continue
            if words[0] == "cd":
                self.lost = any(OPAQUE in m for m in marked) or self.lost and len(words) > 1 and not words[-1].startswith(("/", "~"))
                try:
                    to = _expand(words[1] if len(words) > 1 else "~", self.env, self.home)
                    self.cwd = Path(os.path.normpath(self.cwd / to))
                except Unresolvable:
                    pass
                continue
            found.extend(self._deletes(words, marked))
        return found

    def _deletes(self, words: list[str], marked: list[str]) -> list[Target]:
        # The delete may sit behind a wrapper and its options (`sudo -u x`, `nice -n 5`, `xargs
        # -0`), be named through a variable, or be a script handed to a shell: each word is
        # tried as the command.
        fed, wrapped = self.fed, _command_name(words[0], self.env) in _WRAPPERS
        for i, word in enumerate(words):
            name = _command_name(word, self.env)
            if OPAQUE in marked[i] and (i == 0 or wrapped and (name in SHELLS or name in _WRAPPERS or _may_delete(word))):
                raise Unresolvable(f"{word}, where a command is named")
            if (name in SHELLS or name in ("eval", "ssh")) and any(OPAQUE in w for w in marked[i + 1:]) \
                    and _may_delete(" ".join(words[i + 1:])):
                raise Unresolvable("a script in `$'…'`")
            fed |= name == "xargs"   # from here on: nothing below reads xargs itself
            if name == "eval":
                return self._nested(" ".join(words[i + 1:]))
            if name == "ssh":
                sent = _ssh_words(marked[i + 1:])
                # ssh joins its words, so a script quoted for this shell alone reaches the host in pieces. It is judged
                # whole as well, as it was meant.
                whole = next((s for j, w in enumerate(sent) if _command_name(plain(w), self.env) in SHELLS
                              and (s := _shell_script(sent[j + 1:])) is not None), None)
                host = _ssh_host(marked[i + 1:]) if i == 0 and word == "ssh" and not self.remote else None
                return self._over_ssh(" ".join(sent), fed, host) + (self._over_ssh(whole, fed, host) if whole else [])
            if name in SHELLS:
                script = _shell_script(words[i + 1:])
                if script is not None:
                    return self._nested(script)
            written = HANDLERS.get(name, lambda _a: None)(marked[i + 1:])
            if name in HANDLERS and _undecided(name, marked[i + 1:], written):
                raise Unresolvable("a `$'…'` that may be an option or a command")
            if written is None:
                continue
            if fed:
                raise Unresolvable("xargs " + name)
            return [target for w in written for target in self._target(w)]
        return []


def targets(command: str, cwd: Path, env: dict[str, str]) -> list[Target]:
    """Each recursive delete the command runs, here or over ssh."""
    if MARKS.search(command):
        raise Unresolvable("a control character in the command")
    found = _Reader(cwd, env).read(command)
    if _WIDENED.search(command) and any(t.is_glob or GLOB.search(t.word) for t in found):
        raise Unresolvable("a glob, where the command changes what one matches")
    return found


def _scratchpad(path: str) -> Path:
    """The scratchpad the payload names, as a root. Only the platform's own temp aliases are
    followed: any other link, which a session could make, redirects nothing, because delete targets
    are resolved and the root then never holds them."""
    path = str(Path(path))  # keeps `..`, which collapsed across a link would name another directory
    for alias in ("/tmp", "/var"):
        if path.startswith(alias + "/"):
            return Path(os.path.realpath(alias) + path[len(alias):])
    return Path(path)


def _worktree_root(cwd: Path) -> str:
    """The worktree holding cwd, read under the hook's budget in a hook and under the loaded-host wait
    elsewhere; a miss raises `LocalReadTimeout` naming the read."""
    global _budget
    try:
        import local_workspace
    except ImportError as e:
        raise OSError(f"the local read helper could not load: {e}") from None  # fail closed, like any read that failed
    read = f"git rev-parse --show-toplevel in {cwd}"
    args = ["git", "-C", str(cwd), "rev-parse", "--show-toplevel"]
    if not _hook:
        return local_workspace.local_read(args, read, capture_output=True, text=True).stdout.strip()
    if _budget is None:
        _budget = local_workspace.hook_budget(started=_STARTED)
    return _budget.run(args, read, capture_output=True, text=True).stdout.strip()


def _why_unread() -> str:
    return f" The worktree's root could not be read, so it is not among those: {_unread[-1]}." if _unread else ""


def roots(payload: dict, cwd: Path, scratch: bool = True) -> list[Path]:
    """The worktree holding the command's directory, and this session's scratch where it is asked for."""
    allowed = []
    # Claude does not always put the scratchpad under the session's task directory (#11454), so
    # it is read from the payload, never rebuilt.
    named = payload.get("scratchpad_dir")
    if isinstance(named, str) and os.path.isabs(named):
        allowed.append(_scratchpad(named))
    _unread.clear()
    try:
        top = _worktree_root(cwd)
        if top:
            allowed.append(Path(os.path.realpath(top)))
    except subprocess.TimeoutExpired as e:
        # Fail closed: the worktree is not among the allowed roots, so a delete inside it is refused, and
        # the refusal says the root was not read rather than that the delete was outside it.
        _unread.append(str(e))
    except (OSError, subprocess.SubprocessError):
        pass
    if not scratch:
        return allowed
    session, transcript = payload.get("session_id"), payload.get("transcript_path")
    if isinstance(session, str) and session and isinstance(transcript, str) and transcript:
        project = Path(transcript).parent.name
        allowed.append(Path(os.path.realpath(f"/tmp/claude-{os.getuid()}/{project}/{session}")))
    else:
        # A harness that names no scratch of its own, Codex among them, works under the temp
        # directory: what is inside it passes, the directory and everything above it do not.
        allowed.append(Path(os.path.realpath(tempfile.gettempdir())))
    return allowed


def _inside(path: Path, root: Path, is_glob: bool) -> bool:
    return path == root and is_glob or root in path.parents


class Refusal(NamedTuple):
    why: str                 # the sentence that refuses the delete
    path: str | None = None  # the one path a person may allow, where they may
    danger: str = ""         # what a person is told of it
    host: str | None = None  # the host ssh reaches it on, where it is not this machine


def verdict(payload: dict, env: dict[str, str] | None = None) -> str | None:
    """None to let the call through, otherwise the sentence that refuses it. Every delete of the command is judged
    before a yes is spent: one is spent only where all that is refused is one path a person may allow."""
    tool = payload.get("tool_input") or {}
    command = tool.get("command") if isinstance(tool, dict) else None
    if isinstance(command, list):
        command = shlex.join(str(part) for part in command)
    if not isinstance(command, str):
        return None
    cwd = Path(payload.get("cwd") or os.getcwd())
    env = os.environ.copy() if env is None else env
    _look.clear()
    refused: dict[str, Refusal] = {}   # by what a person would type
    for reading in readings(command):
        for refusal in _judge(reading, payload, cwd, env):
            if refusal.path is None:
                return refusal.why
            refused.setdefault(delete_danger.named(refusal.host, refusal.path), refusal)
    if not refused:
        return None
    one = next(iter(refused.values()))
    if len(refused) > 1:
        return (f"{one.why} A person may allow one path at a time, and this command has {len(refused)} that need it: "
                f"{', '.join(refused)}. Run each delete apart.")
    return _allowed(one, payload)


def judged(path: str, cwd: Path, env: dict[str, str], host: str | None = None) -> Refusal | None:
    """The refusal of one literal path's delete, wherever the asking session keeps its scratch; None where it passes."""
    _look.clear()
    delete = f"rm -rf -- {shlex.quote(path)}"
    return next(_judge(f"ssh {host} {shlex.quote(delete)}" if host else delete, {}, cwd, env, scratch=False), None)


def _allowed(refusal: Refusal, payload: dict) -> str | None:
    """None once a person's yes to the refused path is spent, otherwise the refusal and what to do about it. One
    attempt, in what is left of the hook's time: a hook killed late lets the call through."""
    try:
        import delete_yes
        left = _budget.left("the read of a person's yes") if _budget else delete_yes.WAIT_SECONDS
        said = delete_yes.within(left, lambda: delete_yes.spend(refusal.path, payload, refusal.host))
    except (Exception, SystemExit) as error:
        said = f"Whether a person allowed it could not be read ({error}): run it again."
    return f"{refusal.why} {said}" if said else None


def _judge(command: str, payload: dict, cwd: Path, env: dict[str, str], scratch: bool = True) -> Iterator[Refusal]:
    """The refusals of one reading of the command."""
    try:
        found = targets(command, cwd, env)
    except Unresolvable as error:
        yield Refusal(f"Refused: a recursive delete here has a target the guard cannot resolve ({error}). "
                      f"Name each path literally.")
        return
    except ValueError:
        return
    if not found:
        return
    allowed = roots(payload, cwd, scratch) if any(not t.remote for t in found) else []
    for target in found:
        if target.remote:
            if found_there := _danger(target, [], delete_danger.REMOTE_HOME) or _flaw(target) or _loose(target) \
                    or _unlooked(target):
                yield _refusal_there(target, found_there)
        elif danger := _danger(target, allowed, env.get("HOME") or str(Path.home()), env):
            yield _refusal(target, danger, f"Refused: `{target.word}` is a recursive delete of {target.path}, and "
                                           f"{danger.why}. {_REMEDY}{_why_unread()}")
        elif any(_inside(target.path, root, target.is_glob) for root in allowed):
            if target.is_glob and (why := _matched(target, allowed, env)):
                yield Refusal(f"Refused: `{target.word}` is a recursive delete by a glob, and {why}. {_REMEDY}")
        elif _unread:
            yield Refusal(f"Refused: `{target.word}` is a recursive delete of {target.path}, outside {_names(allowed)}."
                          f"{_why_unread()}")
        elif danger := _flaw(target) or _loose(target) or _checkout(target.path):
            yield _refusal(target, danger, f"Refused: `{target.word}` is a recursive delete of {target.path}, outside "
                                           f"{_names(allowed)}, and {danger.why}. {_REMEDY}")


def _refusal(target: Target, danger: delete_danger.Danger, why: str) -> Refusal:
    """The refusal of a target on this machine, naming its path where a person may allow it: written whole and
    literally, on one line, with the worktree's root read."""
    path = str(target.path)
    loose = _loose(target)
    if delete_danger.NEVER in (danger.standing, loose and loose.standing) or target.flaw or target.is_glob or _unread or not path.isprintable():
        return Refusal(why)
    return Refusal(why, path, danger.why)


def _refusal_there(target: Target, danger: delete_danger.Danger) -> Refusal:
    """The refusal of a target on the host ssh reaches, naming its path where a person may allow it: the host in one
    plain word, and the path whole and exactly as that host is given it."""
    path, look = str(target.path), "" if target.checked or danger.why != _UNSEEN else _look_there(target.path)
    why = (f"Refused: `{target.word}` is a recursive delete of {_shown(target.path)} on {target.host or 'the host ssh reaches'}, "
           f"and {danger.why}. {look}{_REMEDY}")
    loose = _loose(target)
    if delete_danger.NEVER in (danger.standing, loose and loose.standing) or target.flaw or not path.isprintable():
        return Refusal(why)
    if target.host is None or target.word != path:
        return Refusal(f"{why} A person may allow it as `ssh <host> 'rm -rf <path>'`: the host in one plain word, with no "
                       f"option that could lead elsewhere, and the path whole.")
    return Refusal(why, path, danger.why, target.host)


def _flaw(target: Target) -> delete_danger.Danger | None:
    return delete_danger.Danger(target.flaw, delete_danger.NEVER) if target.flaw else None


def _checkout(path: Path) -> delete_danger.Danger | None:
    why = _checkouts(path)
    return delete_danger.Danger(why, delete_danger.PERSON) if why else None


_REMEDY = "Name one literal path to one thing; remove a worktree with `git worktree remove`."


def _globbed(pattern: str) -> Iterator[str | None]:
    """What the shell makes of a glob, with `**` as zsh reads it, or bash under globstar: any depth of directories
    that are not hidden. None once there is no time to look further."""
    names = pattern.split("/")
    if "**" not in names:
        yield from glob.iglob(pattern)
        return
    at = names.index("**")
    head, rest = "/".join(names[:at]) or "/", [n for n in names[at + 1:] if n]
    below = collections.deque(glob.iglob(head) if GLOB.search(head) else [head])
    while below:
        if _late():
            yield None
            return
        directory = below.popleft()
        if rest:
            yield from _globbed("/".join([glob.escape(directory.rstrip("/")), *rest]))
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.name.startswith("."):
                        continue
                    if not rest:
                        yield entry.path
                    if entry.is_dir(follow_symlinks=False):
                        below.append(entry.path)
        except OSError:
            continue


def _matched(target: Target, allowed: list[Path], env: dict[str, str]) -> str | None:
    """Why what the glob matches now is dangerous, though the directory it expands in is the session's own."""
    for match in _globbed(target.pattern):
        if match is None or _late():
            return "it matches too much to look through"
        path, _ = _resolve(match, Path("/"), literal=True)
        one = target._replace(path=path, is_glob=False)
        if danger := _danger(one, allowed, env.get("HOME") or str(Path.home()), env):
            return f"for {path}, {danger.why}"
        if not any(_inside(path, root, False) for root in allowed):
            return f"{path} is outside {_names(allowed)}"
    return None


# What a remote path's own name says it is not a checkout: an app's bundle, a cache, what a build makes.
_MADE = re.compile(r"/(Library/Caches|\.cache)/[^/]|\.app(/|$)|/(node_modules|__pycache__|\.venv|DerivedData|build|dist|target)$")


_UNSEEN = "it may be a repository's checkout, which only that host can say"


def _unlooked(target: Target) -> delete_danger.Danger | None:
    """Whether a checkout stands on the other host is that host's to say."""
    if target.checked or _MADE.search(str(target.path)):
        return None
    return delete_danger.Danger(_UNSEEN, delete_danger.PERSON)


def _look_there(path_: Path) -> str:
    """The look that host can make itself, which needs nobody."""
    path = _shown(path_)
    if not re.fullmatch(r"[\w@%+=:,./~-]+", path):
        path = "~/" + shlex.quote(path[2:]) if path.startswith("~/") else shlex.quote(path)
    return f'Have it look first: `[ -z "$(find {path} -name .git -print -quit)" ] && rm -rf {path}`. '


def _shown(path: Path) -> str:
    return re.sub(rf"^{re.escape(delete_danger.REMOTE_HOME)}(?=/|$)", "~", str(path))


def _danger(target: Target, allowed: list[Path], home: str, env: dict[str, str] | None = None) -> delete_danger.Danger | None:
    """Why the target is dangerous wherever the session works, or None: one no person may allow before one they may."""
    found = list(_dangers(target, allowed, home, env))
    return next((d for d in found if d.standing == delete_danger.NEVER), found[0] if found else None)


def _dangers(target: Target, allowed: list[Path], home: str, env: dict[str, str] | None) -> Iterator[delete_danger.Danger]:
    """A danger that belongs to a directory is the session's own when its ground is that directory, or lies in it,
    and holds the target."""
    Danger, NEVER, PERSON = delete_danger.Danger, delete_danger.NEVER, delete_danger.PERSON
    path = str(target.path)
    inside = [root for root in allowed if _inside(target.path, root, target.is_glob)]
    for found in (delete_danger.another(path, home), delete_danger.root(path, home)):
        if found and not (found.owner and any(delete_danger.holds(found.owner, str(root)) for root in inside)):
            yield found
    if target.remote:
        return
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        state = (env or {}).get(name) or ""
        if not os.path.isabs(state):
            continue
        state = os.path.realpath(state)
        mine = any(delete_danger.holds(state, str(root)) for root in inside)
        if delete_danger.holds(path, state) or delete_danger.holds(state, path) and not mine:
            yield Danger("it holds a harness's own state", NEVER)
    if os.path.isabs(home) and delete_danger.holds(path, os.path.realpath(home)):
        yield Danger("it holds a home directory", NEVER)
    if not inside and any(delete_danger.holds(path, str(root)) for root in allowed):
        yield Danger("it holds this session's own ground", NEVER)
    if target.path.name == ".claude" and (target.path / "worktrees").is_dir():
        yield Danger("it holds the sessions' worktrees", NEVER)
    if target.path.name == ".git" and target.path.parent in allowed:
        yield Danger("it is this checkout's own store", PERSON)
    if os.path.ismount(path):
        yield Danger("it is a mounted volume", PERSON)


def _loose(target: Target) -> delete_danger.Danger | None:
    return delete_danger.loose(str(target.path))


_look: list[float] = []   # when this command's looking ends, from its first look


def _late() -> bool:
    if not _look:
        try:
            left = _budget.left("the look through a delete's targets") if _budget else _LOOK_SECONDS
        except subprocess.TimeoutExpired:
            left = 0.0
        _look.append(time.monotonic() + min(left, _LOOK_SECONDS))
    return time.monotonic() > _look[0]


def _checkouts(path: Path) -> str | None:
    """Why a directory outside the session's ground is not one thing: it is a checkout, or holds one."""
    if path.is_symlink() or not path.is_dir():
        return None
    if (path / ".git").exists():
        return "it is a repository's checkout"
    below = collections.deque([str(path)])
    while below:
        directory = below.popleft()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.name == ".git":
                        return f"it holds a repository's checkout, {directory}"
                    if _late():
                        return "it holds too much to look through for a repository's checkout"
                    if entry.is_dir(follow_symlinks=False):
                        below.append(entry.path)
        except FileNotFoundError:
            continue
        except OSError:
            return f"{directory} in it cannot be read, so whether it holds a repository's checkout is not known"
    return None


def _names(allowed: list[Path]) -> str:
    return " and ".join(str(root) for root in allowed) or "this session's worktree and scratch directories"


def main() -> int:
    argv = sys.argv[1:]
    if argv:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        import verb_help
        if verb_help.help_requested("delete_guard", argv, bare=False):
            print(verb_help.script_help("delete_guard"))
            return 0
        return verb_help.error("delete_guard", f"unexpected arguments: {' '.join(argv)}")
    global _hook
    _hook = True
    try:
        raw = json.load(sys.stdin)
        refusal = verdict(app_hook.claude(raw)) if isinstance(raw, dict) else None
    except Exception:
        return 0
    if refusal is None:
        return 0
    return app_hook.refuse(raw, refusal)


if __name__ == "__main__":
    sys.exit(main())
