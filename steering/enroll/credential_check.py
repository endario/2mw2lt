"""Refuse a shell command that holds a credential, or would print one (#14743). trap_guard.py calls it, so it
runs wherever that hook does.

The rules are the credential scanner's own, `credentialscan/gitleaks.toml`, read here because a hook has neither
the Go scanner nor, on every machine, a gitleaks binary. The scanner's decoding pass and its marker-less minted
run (`minted.go`) are Go and are not run here. No refusal names any part of the value.
"""
from __future__ import annotations

import math
import re
import shlex
import sys
import tomllib
from pathlib import Path

from shell_words import ASSIGNMENT, SHELLS, WRAPPERS, command_at, command_name, heredocs, shell_script, ssh_command

HERE = Path(__file__).resolve().parent
RULES = HERE.parents[1] / "credentialscan" / "gitleaks.toml"

FORM = ('Have the shell fetch it, so the command holds no value: `GH_TOKEN="$(gh auth token)"`, or '
        f'`GH_TOKEN="$("${{STEERING_PYTHON:-python3}}" {HERE / "ghtoken.py"})"`.')
HELD = ("refused: this command holds what reads as a credential (rule {rule}), and a command stays in the process "
        "list and the transcript. " + FORM + " A made-up value for a test goes in by the file edit tool.")
PRINTS = ("refused: this command would print a credential into the transcript. " + FORM + " Or pipe it straight into "
          "what needs it (`gh auth token | … --password-stdin`), never into `cat`, `head` or another that shows it.")

UNREAD = ("refused: this command names a GitHub token, and the check for whether it would print one failed on it. " + FORM
          + " Or write the command more simply.")

# --- the value in the command ---------------------------------------------------------------------------------

def _go_pattern(pattern: str) -> str:
    """A Go regular expression as Python reads it: a flag set midway holds to the end of its group, `\\z` is
    `\\Z`, and a POSIX class is spelled out."""
    pattern = pattern.replace("[:alnum:]", "a-zA-Z0-9")
    out, open_flags, i, in_class = [], [False], 0, False
    while i < len(pattern):
        c = pattern[i]
        if c == "\\":
            out.append("\\Z" if pattern[i + 1] == "z" else pattern[i:i + 2])
            i += 2
            continue
        if in_class:
            in_class = c != "]"
        elif c == "[":
            in_class = True
            # A `]` that opens the class is one of its members.
            head = re.match(r"\[\^?\]?", pattern[i:]).group()
            out.append(head)
            i += len(head)
            continue
        elif pattern.startswith("(?i)", i) and i:
            if not open_flags[-1]:
                out.append("(?i:")
                open_flags[-1] = True
            i += 4
            continue
        elif c == "(":
            open_flags.append(False)
        elif c == ")":
            if open_flags.pop():
                out.append(")")
        elif c == "|" and open_flags[-1]:
            out.append(")|(?i:")
            i += 1
            continue
        out.append(c)
        i += 1
    if open_flags[0]:
        out.append(")")
    return "".join(out)


def compiled(pattern: str) -> re.Pattern:
    return re.compile(_go_pattern(pattern), re.ASCII)


def rules() -> list[dict]:
    with open(RULES, "rb") as f:
        return tomllib.load(f)["rules"]


def _entropy(text: str) -> float:
    return -sum(n / len(text) * math.log2(n / len(text)) for n in map(text.count, set(text))) if text else 0.0


def _allowed(allow: dict, match: str, secret: str, line: str) -> bool:
    checks = []
    if "regexes" in allow:
        target = {"match": match, "line": line}.get(allow.get("regexTarget", ""), secret)
        checks.append(any(compiled(p).search(target) for p in allow["regexes"]))
    if "stopwords" in allow:
        checks.append(any(word in secret.lower() for word in allow["stopwords"]))
    if allow.get("condition") == "AND":
        # A command is no file, so a condition that also names paths never holds.
        return "paths" not in allow and bool(checks) and all(checks)
    return any(checks)


def held(text: str) -> str | None:
    """The id of the first rule that finds a credential in `text`, or None."""
    lower = text.lower()
    for rule in rules():
        # A rule bound to a file's path reads no command.
        if "path" in rule or "regex" not in rule:
            continue
        if "keywords" in rule and not any(word.lower() in lower for word in rule["keywords"]):
            continue
        for found in compiled(rule["regex"]).finditer(text):
            match = found.group().strip("\n")
            group = rule.get("secretGroup", 0)
            secret = (found[group] if group else next((g for g in found.groups() if g), match)) or ""
            if "entropy" in rule and _entropy(secret) <= rule["entropy"]:
                continue
            start = text.rfind("\n", 0, found.start()) + 1
            end = text.find("\n", found.end())
            line = text[start:end if end >= 0 else len(text)]
            if not any(_allowed(a, match, secret, line) for a in rule.get("allowlists", [])):
                return rule["id"]
    return None


# --- the command that would print it --------------------------------------------------------------------------

_SUB = re.compile("\x03([0-9]+)\x03")
_LITERAL_DOLLAR = "\x0e"   # a `$` the shell does not expand
_TOKEN = "\x05"            # a token's own text, put there by the shell outside this one
_UNKNOWN = "\x06"          # text that shell put there which this reading cannot know
_VARIABLES = ("GH_TOKEN", "GITHUB_TOKEN")
_ECHOES = {"echo", "printf", "print"}
# What passes its input through to the screen, whole or in part.
_SHOWS = {"cat", "head", "tail", "tee", "less", "more", "grep", "egrep", "rg", "sed", "awk", "cut", "tr", "sort", "uniq",
          "rev", "fold", "column", "nl", "od", "xxd", "hexdump", "base64", "strings"}
_KEYWORDS = {"!", "if", "then", "else", "elif", "do", "while", "until", "{", "}"}
_DECLARES = {"export", "local", "declare", "typeset", "readonly"}
_DEPTH = 3
_RUNS = SHELLS | WRAPPERS | {"ssh", "eval", "gh", "printenv", "uv"}   # what may follow a command not known to give a token


def _lift(command: str, i: int = 0, closer: str = "") -> tuple[str, list[str], int]:
    """`command` from `i` on one line, up to `closer`: each substitution the shell runs lifted out, its place held
    by its number, and comments dropped. Also answers where it stopped."""
    out, subs, quote, depth, starts = [], [], "", 0, True
    while i < len(command):
        c = command[i]
        if quote == "'":
            quote = "" if c == "'" else quote
            out.append(_LITERAL_DOLLAR if c == "$" else c)
        elif c == "\\":
            after = command[i + 1:i + 2]
            out.append("" if after == "\n" else _LITERAL_DOLLAR if after == "$" else c + after)
            i += 2
            starts = False
            continue
        elif not quote and c == closer and not depth:
            break
        elif command.startswith("$(", i) and not command.startswith("$((", i):
            body, i = _inner(command, i + 2, ")")
            out.append(f"\x03{len(subs)}\x03")
            subs.append(body)
            starts = False
            continue
        elif c == "`":
            end = command.find("`", i + 1)
            end = end if end >= 0 else len(command)
            out.append(f"\x03{len(subs)}\x03")
            subs.append(command[i + 1:end])
            i, starts = end + 1, False
            continue
        elif not quote and c == "#" and starts:
            end = command.find("\n", i)
            i = end if end >= 0 else len(command)
            continue
        else:
            if c == '"':
                quote = "" if quote else c
            elif c == "'" and not quote:
                quote = c
            elif not quote:
                depth += (c == "(") - (c == ")")
            starts = not quote and c in " \t\n;&|()"
            out.append(" ; " if c == "\n" and not quote else c)
        i += 1
    return "".join(out), subs, i


def _inner(command: str, i: int, closer: str) -> tuple[str, int]:
    """The substitution's own text, as written, and the place past its closer."""
    end = _lift(command, i, closer)[2]
    return command[i:end], end + 1


def _holds(name: str) -> str:
    """The pattern of an expansion that gives the variable's value."""
    return rf"\$(?:{name}(?![A-Za-z0-9_])|\{{{name}(?:\}}|:?-[^}}]*\}}?))"


def _given(text: str, emits: list[bool], tainted: set[str]) -> set[str]:
    """`text` as another shell may be given it: this one has already put in each variable's value and each
    substitution's output, whatever quotes the other shell finds around them: a token, or what this reading cannot
    know, read both as nothing and as some word."""
    for name in tainted:
        text = re.sub(_holds(name), _TOKEN, text)
    text = text.replace(_LITERAL_DOLLAR, "$")
    return {_SUB.sub(lambda n: _TOKEN if emits[int(n[1])] else unknown, text) for unknown in ("", _UNKNOWN)}


class Unreadable(Exception):
    """The lexer cannot read the command, such as one with a quote left open."""


def _tokens(lexer: shlex.shlex):
    try:
        yield from lexer
    except ValueError as e:
        raise Unreadable(str(e)) from e


def _pipelines(line: str):
    """Each pipeline of a lifted line: its stages, each the words and the redirections."""
    lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
    lexer.whitespace_split, lexer.commenters = True, ""
    lexer.wordchars += "\x03\x0e" + _TOKEN + _UNKNOWN
    stages, words, redirects, operator = [], [], [], None
    for token in _tokens(lexer):
        if operator:
            fd, symbol = operator
            operator = None
            redirects.append((fd, symbol, token))
        elif set(token) <= set("<>&|;()") and set(token) & set("<>"):
            fd = words.pop() if words and words[-1].isdigit() else ""
            operator = (fd, token)
        elif token in ("|", "|&"):
            stages.append((words, redirects))
            words, redirects = [], []
        elif set(token) <= set(";&|()"):
            if words or redirects or stages:
                yield [*stages, (words, redirects)]
            stages, words, redirects = [], [], []
        else:
            words.append(token)
    if words or redirects or stages:
        yield [*stages, (words, redirects)]


def _to_a_file(redirects) -> bool:
    """Whether the stage's output goes to a file rather than the screen."""
    return any(">" in symbol and fd in ("", "1") and not target.isdigit() and target not in ("/dev/stdout", "/dev/stderr", "/dev/tty")
               for fd, symbol, target in redirects)


def _source(name: str, args: list[str]) -> bool:
    """Whether the command's own output is a token."""
    if "--help" in args:
        return False
    if name == "gh":
        plain = [a for a in args if not a.startswith("-")]
        return (plain[:2] == ["auth", "token"]
                or plain[:2] == ["auth", "status"] and any(a in ("-t", "--show-token") for a in args)
                or plain[:2] == ["config", "get"] and "oauth_token" in plain)
    if name == "printenv":
        return any(a in _VARIABLES for a in args)
    script = next((a for a in args if not a.startswith("-")), "") if "python" in name.lower() or name == "uv" else name
    return script.rsplit("/", 1)[-1] == "ghtoken.py" or name == "uv" and any(a.endswith("ghtoken.py") for a in args)


def prints(command: str, tainted: set[str] | None = None, depth: int = 0) -> bool:
    """Whether running `command` would put a token on its output."""
    if depth > _DEPTH:
        return False
    command, scripts = heredocs(command)
    tainted = set(_VARIABLES) if tainted is None else tainted
    if any(prints(script, tainted, depth + 1) for script in scripts):
        return True
    line, subs, _ = _lift(command)
    emits = [prints(sub, tainted, depth + 1) for sub in subs]

    def carries(word: str) -> bool:
        if _TOKEN in word or any(emits[int(n)] for n in _SUB.findall(word)):
            return True
        return any(re.search(_holds(name), word) for name in tainted)

    def runs(words: list[str], fed: bool, read: set[int]) -> bool:
        """Whether the command `words` gives puts a token on its output itself; `fed`, whether one reaches its input;
        `read`, the commands of this line already read, each by how many words it and what follows it are."""
        at = command_at(words, {})
        if at is None or len(words) - at in read:
            return False
        read.add(len(words) - at)
        name, args = command_name(words[at], {}), words[at + 1:]
        if not ASSIGNMENT.match(words[at]) and carries(words[at]):   # it is run, and "not found" prints it
            return True
        if _UNKNOWN in name:   # it may be one that shows what it is given, a token's source, or one that runs the rest
            return (fed or any(map(carries, words[at:])) or any(_source(known, args) for known in ("gh", "printenv", "uv"))
                    or any(runs(args[i:], fed, read) for i, word in enumerate(args)
                           if command_name(word, {}) in _RUNS or "python" in word or word.endswith("ghtoken.py")))
        if name in SHELLS or name in ("ssh", "eval"):
            nested = " ".join(args) if name == "eval" else ssh_command(args) if name == "ssh" else shell_script(args)
            return nested is not None and any(prints(script, set(tainted), depth + 1) for script in _given(nested, emits, tainted))
        return (_source(name, args) or name in _ECHOES and any(map(carries, args))
                or fed and (name in _SHOWS or name == "xargs" and (all(a.startswith("-") for a in args)
                                                                   or any(command_name(a, {}) in _SHOWS | _ECHOES for a in args))))

    for stages in _pipelines(line):
        flowing = False
        for words, redirects in stages:
            while words and words[0] in _KEYWORDS:
                words = words[1:]
            assignments = []
            while words and (ASSIGNMENT.match(words[0]) or words[0] in _DECLARES):
                assignments.append(words[0])
                words = words[1:]
            for word in assignments:
                if (match := ASSIGNMENT.match(word)) and carries(match[2]):
                    tainted.add(match[1])
            here = any(symbol == "<<<" and carries(target) for _, symbol, target in redirects)
            flowing = runs(words, flowing or here, set()) and not _to_a_file(redirects)
        if flowing:
            return True
    return False


_NAMED = re.compile(r"\boauth_token\b|ghtoken\.py\b|\b(?:GH|GITHUB)_TOKEN\b")
_ASKED = (re.compile(r"\bgh\b"), re.compile(r"\bauth\b"), re.compile(r"\btoken\b|\s-t\b|--show-token"))


def _names_a_token(command: str) -> bool:
    """Whether the command names a token's source or variable anywhere, its quotes and backslashes aside. It is asked
    only when `prints` has failed, so it takes in more than `_source` does."""
    command = re.sub(r"\\\n|[\"'\\]", "", command)
    at = 0
    for word in _ASKED:   # one after the other, so a long command is read once
        found = word.search(command, at)
        if not found:
            return bool(_NAMED.search(command))
        at = found.end()
    return True


def _failed(half: str, error: Exception) -> None:
    """Says on stderr which half failed, never its words: they may quote the command."""
    print(f"trap_guard: the check for {half} did not run ({type(error).__name__})", file=sys.stderr)


def refusal(command: str) -> str | None:
    """The sentence that refuses `command`, or None. One half's failure is said and does not stop the other: a defect
    in `prints` once let every such command through (#15787)."""
    rule = None
    try:
        rule = held(command)
    except Exception as e:
        _failed("a credential the command holds", e)
    if rule:
        return HELD.replace("{rule}", rule)
    try:
        if prints(command):
            return PRINTS
    except Unreadable:   # which trap_guard lets through
        pass
    except Exception as e:
        _failed("a credential the command prints", e)
        if _names_a_token(command):
            return UNREAD
    return None
