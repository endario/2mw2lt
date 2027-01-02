"""How the plugin's shell guards read a command: its segments, its words and its variables, as far as
they can be known without running the shell (#3909, #4551). `delete_guard.py` and `trap_guard.py`
both read a command through here."""
from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

VARIABLE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)(?::?-([^}]*))?\}|([A-Za-z_][A-Za-z0-9_]*))")
ASSIGNMENT = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}

# ssh's single-letter options that take a value: the host is the first word after them.
SSH_VALUED = set("BbcDEeFIiJLlmOoPpQRSWw")
# Words that run the word after them, with options of their own: the command is further along.
WRAPPERS = {"sudo", "env", "timeout", "nice", "nohup", "exec", "command", "time", "doas"}
# Each one's options that take the word after them: `-n` is nice's number and sudo's "ask nothing" (#15827).
WRAPPER_VALUED = {
    "sudo": ("CDghpRrTtUu", {"--chdir", "--chroot", "--close-from", "--command-timeout", "--group", "--host", "--other-user",
                             "--prompt", "--role", "--type", "--user"}),
    "doas": ("Cu", set()), "env": ("aCPu", {"--argv0", "--chdir", "--unset"}), "nice": ("n", {"--adjustment"}), "exec": ("a", set()),
    "time": ("fo", {"--format", "--output"}), "timeout": ("ks", {"--kill-after", "--signal"}),
    "xargs": ("adEIJLnPRSs", {"--arg-file", "--delimiter", "--max-args", "--max-chars", "--max-procs", "--process-slot-var"})}
# The shell's own words that a command may stand straight after.
OPENERS = {"if", "then", "elif", "else", "while", "until", "do", "{", "!"}


class Unresolvable(Exception):
    pass


COMMENT_LINE = re.compile(r"^[ \t]*#.*", re.M)


def readings(command: str) -> list[str]:
    """The command as written and, where it has whole comment lines, with them emptied. A guard
    refuses on either: as written, a comment takes every later line with it from the lexer."""
    bare = COMMENT_LINE.sub("", command)
    return [command] if bare == command else [command, bare]


QUOTED = "\x02"  # what mark_quoted puts before a `$` the shell expands inside double quotes
KEPT = "\x01"  # whitespace the shell does not split at, in the value of a marked variable
_MARKED = re.compile(f"{QUOTED}?{VARIABLE.pattern}")
_LITERAL = {"*": "\x04", "?": "\x05", "[": "\x06"}  # what mark_quoted writes for a glob's mark the shell reads as itself


# A string with its escapes, `$'…'`, or in the reader's language, `$"…"`: what it says is not read here.
_DOLLARED = re.compile(r"\$(?:'((?:[^'\\]|\\.)*)'|\"((?:[^\"\\]|\\.)*)\")", re.S)
OPAQUE = "\x07"  # what mark_quoted puts before one
MARKS = re.compile("[\x01-\x07]")


def mark_quoted(command: str) -> str:
    """The command on one line, its comments taken out, each `$` it expands inside double quotes marked, since the shell splits
    what the others give, each glob mark that is quoted or escaped written as its literal, and each `$'…'` marked."""
    out, quote, i, starts = [], "", 0, True
    while i < len(command):
        c = command[i]
        if not quote and c == "#" and starts:
            end = command.find("\n", i)
            i = end if end >= 0 else len(command)
            continue
        if not quote and c == "$" and (match := _DOLLARED.match(command, i)):
            body = shlex.quote(match[1] if match[1] is not None else match[2])
            out.append(OPAQUE + "".join(_LITERAL.get(b, b) for b in body))
            i, starts = match.end(), False
            continue
        if c == "\\" and quote != "'":
            after = command[i + 1:i + 2]
            if after == "\n":   # the line goes on
                i += 2
                continue
            starts = False
            out.append(_LITERAL[after] if after in _LITERAL and not quote else c + _LITERAL.get(after, after))
            i += 2
            continue
        starts = not quote and c in " \t\n;&|()"
        if c in "'\"" and quote in ("", c):
            quote = "" if quote else c
        out.append(QUOTED + c if c == "$" and quote == '"' else _LITERAL.get(c, c) if quote else " ; " if c == "\n" else c)
        i += 1
    return "".join(out)


def unglobbed(text: str) -> str:
    """The text with each literal glob mark as it was written."""
    for mark, literal in _LITERAL.items():
        text = text.replace(literal, mark)
    return text


def plain(text: str) -> str:
    """The text with nothing marked."""
    return unglobbed(text).replace(QUOTED, "").replace(OPAQUE, "")


def glob_of(text: str) -> str:
    """The pattern the shell expands, its literal marks escaped."""
    for mark, literal in _LITERAL.items():
        text = text.replace(literal, f"[{mark}]")
    return text


def segments(command: str, marked: bool = False) -> list[list[str]]:
    """Its commands, each a list of words. What mark_quoted wrote holds no comment, and no line's end but a quoted one."""
    lexer = shlex.shlex(command if marked else command.replace("\n", " ; "), posix=True, punctuation_chars=True)
    if marked:
        lexer.commenters = ""
    lexer.whitespace_split = True
    segments, current, redirected = [], [], False
    for token in lexer:
        if redirected:
            redirected = False
        elif token and set(token) <= set(";&|()"):
            if current:
                segments.append(current)
            current = []
        elif token and set(token) <= set("<>&") and set(token) & set("<>"):
            # A redirection's file is not a delete target, nor is the descriptor before it.
            redirected = True
            if current and current[-1].isdigit():
                current.pop()
        else:
            current.append(token)
    if current:
        segments.append(current)
    return segments


def expand(word: str, env: dict[str, str | None], home: str | None = None) -> str:
    if "$(" in word or "`" in word or "$((" in word:
        raise Unresolvable(word)

    def value(match: re.Match) -> str:
        name = match.group(1) or match.group(3)
        got = env.get(name, "")
        if got is None:
            raise Unresolvable(word)
        if not got and match.group(2) is not None:
            got = match.group(2)
        return re.sub(r"\s", KEPT, got) if match.group(0).startswith(QUOTED) else got

    expanded = _MARKED.sub(value, word)
    if "$" in expanded.replace("$$", ""):
        raise Unresolvable(word)
    if expanded == "~" or expanded.startswith("~/"):
        if "HOME" in env and not env["HOME"]:
            raise Unresolvable(word)
        expanded = (env.get("HOME") or home or str(Path.home())) + expanded[1:]
    return expanded


def assigned(value: str, env: dict[str, str | None], home: str | None = None) -> str | None:
    """A variable's new value, or None when only running the shell would tell: a delete that
    later names it is unresolvable, and nothing else is judged by it."""
    try:
        return expand(value, env, home)
    except Unresolvable:
        return None


def command_name(word: str, env: dict[str, str | None]) -> str:
    try:
        return os.path.basename(expand(word, env))
    except Unresolvable:
        return os.path.basename(word)


def shell_script(args: list[str]) -> str | None:
    """The script of `sh -c script`, or None. Each `o` or `O` among the options takes a word after them."""
    i, script = 0, False
    while i < len(args) and args[i][:1] in ("-", "+") and args[i] not in ("-", "--"):
        arg, i = args[i], i + 1
        if arg.startswith("--"):
            i += arg in ("--rcfile", "--init-file")
            continue
        script |= arg[0] == "-" and "c" in arg
        i += arg.lower().count("o")
    i += args[i:i + 1] == ["--"]
    return args[i] if script and i < len(args) else None


HEREDOC = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")


def heredocs(command: str) -> tuple[str, list[str]]:
    """The command with each here-document's body taken out, and the bodies a shell or ssh reads as its script."""
    out, scripts = heredoc_scripts(command)
    return out, [script for script, _, _ in scripts]


def heredoc_scripts(command: str) -> tuple[str, list[tuple[str, bool, bool]]]:
    """heredocs, each script beside whether ssh carries it to another host, and whether this shell expands it
    first, as it does where the delimiter is not quoted. A body handed to `git commit -F -` or a
    pull request's `--body-file -` is words, and a guard that read them as commands would refuse a message that
    describes it."""
    lines, out, scripts, i = command.split("\n"), [], [], 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        i += 1
        for m in HEREDOC.finditer(line):
            dash, quote, word = m.groups()
            body = []
            while i < len(lines):
                text = lines[i]
                i += 1
                if (text.lstrip("\t") if dash else text) == word:
                    break
                body.append(text)
            # Whatever reads the body on this line, piped or not: a shell or ssh anywhere on it runs it.
            if _readers(line):
                scripts.append(("\n".join(body), _ssh_reads(line, m.start()), not quote))
    return "\n".join(out), scripts


def _readers(text: str) -> set[str]:
    return {os.path.basename(w) for w in re.findall(r"[^\s;&|()<>]+", text)} & (SHELLS | {"ssh", "eval"})


def _ssh_reads(line: str, at: int) -> bool:
    """Whether the here-document at that place goes to ssh: the first command of its own pipeline, from the one it
    is written on, that could run it."""
    begin = max((m.end() for m in re.finditer(r";|&&|\|", line[:at])), default=0)
    end = re.search(r";|&&|\|\|", line[at:])
    pipeline = line[begin: at + end.start() if end else len(line)]
    return next(("ssh" in readers for part in pipeline.split("|") if (readers := _readers(part))), False)


def ssh_command(args: list[str]) -> str | None:
    """The remote command of `ssh [options] host command...`, or None."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        flags = args[i][1:]
        i += 2 if len(flags) == 1 and flags in SSH_VALUED else 1
    rest = args[i + 1:]
    return " ".join(rest) if rest else None


def past_options(name: str, words: list[str], i: int) -> int:
    """Where a wrapper's own options end, from i: a letter that takes a value takes the rest of its word, or the next."""
    letters, long = WRAPPER_VALUED.get(name, ("", set()))
    while i < len(words) and words[i].startswith("-"):
        word, i = words[i], i + 1
        if word == "--":
            break
        valued = next((n for n, c in enumerate(word) if n and c in letters), None)
        i += word in long if word.startswith("--") else valued == len(word) - 1
    return i


def command_at(words: list[str], env: dict) -> int | None:
    """Where the command is among a segment's words, past any wrapper and its options."""
    i = 0
    while i < len(words):
        name = command_name(words[i], env)
        if name not in WRAPPERS:
            return i
        i = past_options(name, words, i + 1)
        i += name == "timeout"                       # the duration
        while name == "time" and words[i:i + 1] and words[i] in OPENERS:   # the shell's own `time` takes a whole pipeline
            i += 1
        while name in ("env", "sudo") and i < len(words) and ASSIGNMENT.match(words[i]):
            i += 1
    return None
