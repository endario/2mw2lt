#!/usr/bin/env python3
"""Refuse a native read of another app's container on a Mac (#4163, doc 179).

A PreToolUse hook on the tools that read a path in the harness itself, for a harness whose settings
refuse whole tools and no path: ZCode. On a Mac a read inside `~/Library/Containers/<app>/Data` or
`~/Library/Group Containers` holds the session on an App Data dialog until a person answers, and an
Allow covers the one process that asked. Claude Code refuses the same reads by the launch's own
settings (`permissions.deny`), and every caged run by its Seatbelt profile, so neither needs this.
A shell command is not judged: what it reads is its own to say, and the never-walk trap (doc 08) is
what keeps it out. Anything else, including its own failure, lets the call through.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import python_floor  # noqa: E402
python_floor.hook(blocking=True)  # PreToolUse: an exit 2 refuses the tool call

import json  # noqa: E402
import os  # noqa: E402
import unicodedata  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import app_hook  # noqa: E402

# Where macOS keeps another app's data, under the session's home (doc 179 §1).
TREES = ("Library/Containers", "Library/Group Containers")

# The data volume is spelled twice on a Mac: where it is mounted, and where its firmlinks show
# parts of it beside the system, which `/usr/share/firmlinks` names. The guard takes the two that
# hold a home: under /Users and /private a path spelled one way is the other. The other firmlinks
# hold no home, so under them, and under a directory no firmlink shows, a path is named as spelled.
DATA_VOLUME = "/system/volumes/data"
FIRMLINKED = ("users", "private")

WHY = ("another app's container, and a read there holds this session on an App Data dialog until the "
       "owner answers (#4163).")


def fold(path: str) -> str:
    """path as APFS compares names: case-blind, and in one Unicode form, since the volume answers
    NFC and NFD alike. Decomposed before the fold and composed again after it: the fold composes
    a letter with some of its marks and leaves others, so folded apart, a spelling and its
    decomposed one answer differently where APFS answers one name. A leading `//` is the one
    slash the kernel answers."""
    path = unicodedata.normalize("NFC", unicodedata.normalize("NFD", path).casefold())
    return path[1:] if path.startswith("//") else path


def spellings(path: str) -> list[str]:
    """path folded, as the one directory it names under each of the data volume's two spellings,
    and as itself alone where no firmlink joins them."""
    if path.startswith(DATA_VOLUME + "/"):
        under = path[len(DATA_VOLUME) + 1:]
        return ["/" + under, path] if under.split("/", 1)[0] in FIRMLINKED else [path]
    top = path.split("/", 2)
    return [path, DATA_VOLUME + path] if len(top) > 1 and top[1] in FIRMLINKED else [path]


def reach(path: str, home: str, cwd: str = "") -> tuple[str, bool] | None:
    """The container tree path reaches, and whether path holds it rather than lies under it, or
    None when it reaches neither: as written, with `~` the session's home, `.` and `..` folded, a
    relative path the working directory's. The data volume's two spellings are one path here. A
    link that leads there is not followed: to follow one is to read it."""
    if path == "~" or path.startswith("~/"):
        path = home + path[1:]
    elif not path.startswith("/"):
        path = os.path.join(cwd or os.getcwd(), path)
    path = fold(os.path.normpath(path))

    def inside(p: str, dir_: str) -> bool:
        return p == dir_ or p.startswith(dir_ if dir_ == "/" else dir_ + os.sep)

    def either(under: str, over: str) -> bool:
        """Whether a spelling of `under` lies inside a spelling of `over`."""
        return any(inside(p, d) for p in spellings(under) for d in spellings(over))

    roots = [fold(os.path.normpath(os.path.join(home, tree))) for tree in TREES]
    for tree, root in zip(TREES, roots):
        if either(path, root):
            return os.path.join(home, tree), False
    for tree, root in zip(TREES, roots):
        # A search rooted above a tree reads it: the home itself, its Library, anything on the way down.
        if either(root, path):
            return os.path.join(home, tree), True
    return None


def verdict(payload: dict, env: dict[str, str] | None = None, darwin: bool | None = None) -> str | None:
    """None to let the call through, otherwise the sentence that refuses it."""
    if not (sys.platform == "darwin" if darwin is None else darwin):
        return None
    tool = payload.get("tool_input")
    if not isinstance(tool, dict):
        return None
    env = os.environ if env is None else env
    home = env.get("HOME") or os.path.expanduser("~")
    if not home:
        return None
    cwd = payload.get("cwd")
    cwd = cwd if isinstance(cwd, str) else ""
    # A read names its file; a search names its root in `path`, and with none searches the call's
    # working directory. Its `pattern` is never a root: Grep's is the content's regex, and Glob's is
    # matched against what the walk of the root finds (ZCode 4.0.0-49). With no root, and no working
    # directory in the payload, the hook's own stands in: it runs in the call's.
    named = [tool[k] for k in ("file_path", "path") if isinstance(tool.get(k), str) and tool[k]] or ["."]
    for path in named:
        found = reach(path, home, cwd) if path else None
        if found is None:
            continue
        tree, holds = found
        if holds:
            return (f"Refused: {path} holds {tree}, {WHY} Name a narrower directory, and read nothing under "
                    "`~/Library/Containers` or `~/Library/Group Containers`.")
        return (f"Refused: {path} is inside {tree}, {WHY} Read nothing under `~/Library/Containers` or "
                "`~/Library/Group Containers`.")


def main() -> int:
    argv = sys.argv[1:]
    if argv:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        import verb_help
        if verb_help.help_requested("container_guard", argv, bare=False):
            print(verb_help.script_help("container_guard"))
            return 0
        return verb_help.error("container_guard", f"unexpected arguments: {' '.join(argv)}")
    try:
        raw = json.load(sys.stdin)
        refusal = verdict(app_hook.claude(raw)) if isinstance(raw, dict) else None
    except Exception as error:
        # Let through, and not silently: a guard that cannot judge a call looks otherwise like one
        # that passed it. The type alone — a message may carry the path it was reading.
        print(f"container_guard: {type(error).__name__} kept it from judging; the call passes", file=sys.stderr)
        return 0
    if refusal is None:
        return 0
    return app_hook.refuse(raw, refusal)


if __name__ == "__main__":
    sys.exit(main())
