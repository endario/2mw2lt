"""The tests and guards that name what a branch touched: a file it changed, a name or a quoted text it
removed (#15704). `gate.py review` prints them, since a test in another language or another tree is
the one its author does not think to run. A match is textual, in a file of any kind a test directory or
a test's name marks, for the names whose declarations the patterns below know; a guard broken by
behaviour alone is not seen.
"""
from __future__ import annotations

import re
import shlex
import subprocess
import sys
from pathlib import Path

# By a directory or a word of the file's own name, whatever it is written in: a guard's data names things too.
TEST = re.compile(r"(^|/)([^/]*[._-])?(tests?|specs?|e2e|__tests__|checks?|guards?|testing|testdata|testfixture|cypress|features)/|"
                  r"(^|[/._-])(tests?|specs?|checks?|guards?|conftest)([._-][^/]*)?$|\.(cy\.\w+|feature|t)$", re.I)
CAMEL = re.compile(r"(^|/)([Tt]est|[Ss]pec)[A-Z0-9][^/]*$|[A-Za-z0-9](Test|Spec|Guard)(s|[A-Z][^/.]*)?(\.\w+$|/)")
WORD = re.compile(r"\w+")
# What a declaration puts before the name it gives, over the languages that have one.
KEYWORD = (r"(?:const|let|var|val|function|func|fun|fn|def|defp|defmodule|defmacro|class|struct|record|object|protocol|trait|"
           r"interface|type|typealias|enum|namespace|module|mod|macro_rules!|table|view|index|trigger|procedure)")
DECLARED = re.compile(rf"\b{KEYWORD}\*?\s+(?:\([^)]*\)\s*)?(?:if\s+(?:not\s+)?exists\s+)?(?:\w+\.)*([A-Za-z_$]\w*)", re.I)
# A name given a value where its line begins, and those an export or a group of declarations lists.
GIVEN = re.compile(r"^\s*(?:export\s+|readonly\s+|local\s+|static\s+)*([A-Za-z_]\w*)\s*(?::[^=]+)?=(?!=)|^\s+([A-Z]\w*)\b(?=\s+[\w*\[]|\s*$)")
LISTED = re.compile(r"\bexport\s*(?:type\s*)?\{([^}]*)\}")
# A type before its name, as C and its kin declare: a function, or a variable that ends or is given a value there.
TYPED = re.compile(r"^\s*(?!(?:return|await|throw|new|else|yield|case|goto|delete|raise|in|not|and|or)\b)"
                   r"(?:[A-Za-z_][\w:.]*(?:<[^()<>]*(?:<[^()<>]*(?:<[^()<>]*>[^()<>]*)*>[^()<>]*)*>)?(?:\[\])?[\s*&]+)+([A-Za-z_]\w*)"
                   r"\s*(?:\(|\[[^\]]*\]\s*[=;]|[=;](?!=))")
SHELL = re.compile(r"^\s*(?:function\s+)?([A-Za-z_][\w-]*)\s*\(\)\s*(?:[{(]|$)")
DEFINE = re.compile(r"^\s*#\s*define\s+(\w+)")
# Several names given at once, and a member of a class, a record or a list of cases.
MANY = re.compile(r"^\s*(?:(?:export|const|let|var|val)\s+)*[(\[{]?\s*(\w+(?:\s*,\s*\w+)+)\s*[)\]}]?\s*(?::?=(?!=)|[\w.*\[\]]+\s*$)")
MEMBER = re.compile(r"^\s+(?:(?:private|public|protected|readonly|static|pub|case)\s+)*([A-Za-z_]\w*)[?!]?\s*(?::\s*\S|,\s*$|\([^()]*\)\s*[,;]\s*$)")
COMMENT = re.compile(r"\s*(?:#(?!\s*define)|//|/?\*|--|<!--)")
PROSE = (".md", ".mdx", ".txt", ".rst")
STRING = re.compile(r'''"((?:[^"\\\n]|\\.)*)"|'((?:[^'\\\n]|\\.)*)'|`([^`\\\n]+)`''')
STEMMED = ("ts", "tsx", "mts", "cts", "mjs", "cjs", "js", "jsx", "rb")   # whose imports leave the extension out
WIDE = 4        # a term more untouched test files than this hold is counted, not listed file by file
LARGE = 300     # changed files past which no list is short enough to read
SECONDS = 20    # each git read's bound


def git(here: Path, *args: str, given: str | None = None) -> bytes:
    p = subprocess.run(["git", "-C", str(here), *args], capture_output=True, timeout=SECONDS,
                       input=None if given is None else given.encode())
    if p.returncode:
        raise OSError(f"git {args[0]}: {p.stderr.decode(errors='replace').strip()[-200:]}")
    return p.stdout


def texts(here: Path, commit: str, paths: list[str]) -> dict[str, str]:
    """Each of `paths` at `commit` and what it holds, those absent there or binary left out."""
    paths = [path for path in paths if "\n" not in path]
    out, found, at = git(here, "cat-file", "--batch", given="".join(f"{commit}:{path}\n" for path in paths)), {}, 0
    for path in paths:
        end = out.index(b"\n", at)
        head, at = out[at:end].rsplit(b" ", 2), end + 1
        if head[-1] == b"missing" or not head[-1].isdigit():
            continue
        body, at = out[at:at + int(head[-1])], at + int(head[-1]) + 1
        if head[-2] == b"blob" and b"\0" not in body[:8000]:
            found[path] = body.decode(errors="replace")
    return found


def holds(text: str, term: str) -> bool:
    """Whether `text` has `term` standing on its own, no part of a longer word."""
    before, after = r"(?<!\w)" if WORD.match(term) else "", r"(?!\w)" if WORD.match(term[-1]) else ""
    return term in text and re.search(before + re.escape(term) + after, text) is not None


def said(line: str) -> dict[tuple[str, str], str]:
    """The names a line declares, each with the words that declare it, and the texts it quotes, to how each is told.
    A name is its declaration's: `assert f()` does not keep a `def f()` that went."""
    quoted = {("quoted", text): f'says the removed "{text[:60]}"' for m in STRING.finditer(line)
              if (text := m[1] or m[2] or m[3] or "").strip()}
    if COMMENT.match(line):
        return quoted
    names = {(m[0][:m.start(1) - m.start()].split()[0], m[1]) for m in DECLARED.finditer(line)}
    names |= {("()", m[1]) for m in SHELL.finditer(line)} | {("=", m[1] or m[2]) for m in GIVEN.finditer(line)}
    names |= {(" ".join(m[0][:m.start(1) - m.start()].split()), m[1]) for m in TYPED.finditer(line)}
    names |= {("export", name) for m in LISTED.finditer(line) for name in WORD.findall(m[1]) if name not in ("as", "type", "default")}
    names |= {("#define", m[1]) for m in DEFINE.finditer(line)} | {(":", m[1]) for m in MEMBER.finditer(line)}
    names |= {(",", name) for m in MANY.finditer(line) for name in WORD.findall(m[1])}
    return {**quoted, **{(how, name): f"names the removed {name}" for how, name in names}}


def terms(here: Path, base: str, head: str, changed: list[list[str]]) -> dict[str, str]:
    """Each text whose holder is worth running, and what is told of the holder."""
    found: dict[str, str] = {}
    for status, *paths in changed:
        for path in paths:
            name = path.rsplit("/", 1)[-1]
            stem, _, ext = name.rpartition(".")
            found.setdefault(name, f"names {name}")
            found.setdefault("/".join(path.split("/")[-2:]), f"names {path}")   # told apart, where many share the name
            if ext == "py":
                found.setdefault(f"import {stem}", f"imports {name}")
                found.setdefault(f"from {stem} import", f"imports {name}")
                found.setdefault(f"from .{stem} import", f"imports {name}")
                if "/" in path:
                    found.setdefault(".".join([path.split("/")[-2], stem]), f"imports {name}")
            elif ext in STEMMED:
                for quote in "\"'":
                    found.setdefault(f"/{stem}{quote}", f"imports {name}")
    was = texts(here, base, [paths[0] for status, *paths in changed if status != "A"])
    now = texts(here, head, [paths[-1] for status, *paths in changed if status != "D"])
    for status, *paths in changed:
        before, after = was.get(paths[0], ""), now.get(paths[-1], "")
        gone = {key: why for line in set(before.splitlines()) - set(after.splitlines()) for key, why in said(line).items()
                if key[0] == "quoted" or not paths[0].endswith(PROSE)}
        # What the file still declares or quotes is kept; a use of a name that it no longer declares is not.
        for line in set(after.splitlines()) if gone else ():
            for key in said(line):
                gone.pop(key, None)
        found.update((term, why) for (_, term), why in gone.items())
    return found


def named(here: Path, base: str, head: str = "HEAD", wide: float = WIDE) -> tuple[list[tuple[str, str]], list[tuple[str, int]]]:
    """Each (test file, why) at `head` that the change left alone, the surest reasons first, and each (term, how
    many such files hold it) that is too widely held to list them."""
    diff = git(here, "-c", "core.quotePath=false", "diff", "--name-status", "-z", "-M", base, head)
    parts, changed = iter(diff.decode(errors="replace").split("\0")), []
    for status in parts:
        if status:
            changed.append([status, *(next(parts) for _ in range(2 if status[0] in "RC" else 1))])
    found = terms(here, base, head, changed)
    by_word: dict[str, list[str]] = {}
    for term in found:
        by_word.setdefault(max(WORD.findall(term) or [""], key=len), []).append(term)   # under "", one of marks alone
    touched = {path for _, *paths in changed for path in paths}
    tests = [path for path in git(here, "ls-tree", "-r", "-z", "--name-only", head).decode(errors="replace").split("\0")
             if (TEST.search(path) or CAMEL.search(path)) and path not in touched]
    hits: dict[str, list[str]] = {}
    for file, text in texts(here, head, tests).items():
        for word in by_word.keys() & {"", *WORD.findall(text)}:
            for term in by_word[word]:
                # An import has a directory before its last part, where a URL's path of one part has its quote.
                imported = term[-1] in "\"'" and found[term].startswith("imports")
                if re.search(rf"[\w.@-]{re.escape(term)}", text) if imported else holds(text, term):
                    hits.setdefault(term, []).append(file)
    why: dict[str, str] = {}
    order = sorted(hits, key=lambda term: ("the removed" not in found[term], len(hits[term]), term))
    for term in order:
        if len(hits[term]) <= wide:
            for file in sorted(hits[term]):
                why.setdefault(file, found[term])
    return list(why.items()), [(term, len(hits[term])) for term in order if len(hits[term]) > wide]


def base_of(here: Path, head: str = "HEAD") -> str:
    """Where the branch left the default branch."""
    for trunk in ("refs/remotes/origin/HEAD", "refs/remotes/origin/main", "refs/heads/main"):
        try:
            return git(here, "merge-base", trunk, head).decode().strip()
        except OSError as e:
            failed = e
    raise failed


def pull_base(here: Path, repo: str, pr: int) -> str:
    """Where the branch left the branch its pull request merges into."""
    p = subprocess.run(["gh", "pr", "view", str(pr), "-R", repo, "--json", "baseRefName", "--jq", ".baseRefName"],
                       capture_output=True, text=True, timeout=SECONDS)
    if p.returncode or not p.stdout.strip():
        raise OSError(f"the base of #{pr} could not be read: {p.stderr.strip()[-200:]}")
    git(here, "fetch", "-q", "origin", f"refs/heads/{p.stdout.strip()}")   # the checkout's own copy of it may be old
    return git(here, "merge-base", "FETCH_HEAD", "HEAD").decode().strip()


def report(here: Path, repo: str = "", pr: int = 0) -> str:
    """The lines gate.py prints, empty where no test names anything the branch touched."""
    here = Path(git(here, "rev-parse", "--show-toplevel").decode().rstrip("\n"))   # paths are read from the root
    base, lines = "", []
    if pr:
        try:
            base = pull_base(here, repo, pr)
        except (OSError, subprocess.SubprocessError) as e:
            lines = [f"Tests naming this change are looked for from the default branch: {e}"]
    base = base or base_of(here)
    size = len(git(here, "diff", "--name-only", base, "HEAD").splitlines())
    if size > LARGE:
        return "\n".join([*lines, f"Tests naming this change were not looked for: it changes {size} files."])
    found, wide = named(here, base)
    if found:
        lines += ["Tests that name what this branch changed or removed, and that it does not touch:",
                  *(f"  {file}  ({why})" for file, why in found)]
    if wide:
        head = git(here, "rev-parse", "HEAD").decode().strip()
        every = shlex.join([sys.executable, str(Path(__file__).resolve()), str(here), base, head])
        lines += [f"Held by more than {WIDE} such tests each, so counted; `{every}` lists every test:",
                  "  " + ", ".join(f"{term} {count}" for term, count in wide)]
    return "\n".join(lines)


if __name__ == "__main__":   # every test, however many hold what names it
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from verb_help import error, help_requested, script_help
    if help_requested("named_tests", sys.argv[1:]):
        sys.exit(print(script_help("named_tests")))
    if len(sys.argv) != 4:
        sys.exit(error("named_tests", "it takes a checkout, a base and a head"))
    for file, why in named(Path(sys.argv[1]), sys.argv[2], sys.argv[3], float("inf"))[0]:
        print(f"{file}  ({why})")
