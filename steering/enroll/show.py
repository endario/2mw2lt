#!/usr/bin/env python3
"""`show.py [--provider <harness>] [--provider-session <id>] <session> <picture>... [--name "<words>"]`: puts
pictures from this machine in the session's conversation, on the desk and the phone, for a day
(documentation/steering/plans/15910-show/design.md). PNG, JPEG, WebP or GIF; several stand as one set, turned through
in the order given. At most 60, and 20 MiB together.

A credential visible in a picture cannot be found by any scan: look at it before showing it.

It prints `shown <id> <width>x<height> until <time>: <name>` for each, after `showing <n> pictures[: <name>]` for a set:
what the desk and the phone draw the card from (console/src/desk/shown.ts)."""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from bind import Refused  # noqa: E402
from connect import speaker_flags, speaking_as  # noqa: E402
from door import occurrence  # noqa: E402
from local_workspace import required_workspace_root  # noqa: E402
import mail  # noqa: E402
import session_routes  # noqa: E402
from verb_help import error, help_requested, script_help  # noqa: E402

# The platform's own bound (coordination/internal/attachments/picture.go), checked before anything is sent.
BYTES_MAX = 20 << 20
PICTURES_MAX = 60
TOO_LARGE = f"{{:.1f}} MiB, and what is shown at once is at most {BYTES_MAX >> 20} MiB"


def _until(value: object) -> str | None:
    """The time a picture goes, to the second, or None when `value` is none in UTC."""
    m = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?Z", value) if isinstance(value, str) else None
    return f"{m[1]}Z" if m else None


def _is_side(value: object) -> bool:
    return type(value) is int and value > 0


def _is_picture(value: object) -> bool:
    return isinstance(value, dict) and mail.is_id(value.get("id")) and isinstance(value.get("name"), str) and bool(value["name"]) \
        and "\n" not in value["name"] and _is_side(value.get("width")) and _is_side(value.get("height"))


def read(paths: list[Path]) -> list[bytes]:
    """Every picture's bytes, or why they cannot be shown, before any is sent."""
    if len(paths) > PICTURES_MAX:
        raise OSError(f"{len(paths)} pictures, and a set is at most {PICTURES_MAX}")
    for path in paths:
        if not path.is_file():
            raise OSError(f"{path} is not a file")
    if (size := sum(path.stat().st_size for path in paths)) > BYTES_MAX:
        raise OSError(TOO_LARGE.format(size / (1 << 20)))
    return [path.read_bytes() for path in paths]


def body(names: list[str], pictures: list[bytes]) -> bytes:
    """One request, so what is shown together is kept together or not at all: each picture's name and size on the first
    line, then their bytes. A name keeps only what follows its last slash there, which in words is no path."""
    head = [{"name": n.replace("/", "-").replace("\\", "-").encode(errors="replace").decode(), "size": len(p)} for n, p in zip(names, pictures)]
    return b"".join([json.dumps(head, ensure_ascii=False).encode(), b"\n", *pictures])


def show(session: str, token: str, raw: bytes, count: int) -> dict:
    return mail.answered("pictures", session_routes.post(f"/sessions/{urllib.parse.quote(session, safe='')}/shown", {}, occurrence(),
                                                         session_routes.SESSION_CARRIER, token, mail.UPLOAD_TIMEOUT,
                                                         raw=raw, extra={"Content-Type": "application/octet-stream"}),
                         {"expires_at": lambda v: _until(v) is not None,
                          "pictures": lambda v: isinstance(v, list) and len(v) == count and all(map(_is_picture, v))})


def main(argv: list[str]) -> int:
    if help_requested("show", argv):
        print(script_help("show"))
        return 0
    parsed = speaker_flags(argv, also=())
    if parsed is None:
        return error("show", "malformed speaker flags")
    flags, args = parsed
    name = None
    if len(args) > 2 and args[-2] == "--name":
        name, args = args[-1].strip(), args[:-2]
    if len(args) < 2 or name == "" or any(a.startswith("--") for a in args[1:]):
        return error("show", 'show requires a session and its pictures, and takes --name "<words>" last')
    session, paths = args[0], [Path(a) for a in args[1:]]
    try:
        pictures = read(paths)
        raw = body([name] if name and len(paths) == 1 else [p.name for p in paths], pictures)
        if len(raw) > BYTES_MAX:
            raise OSError(TOO_LARGE.format(len(raw) / (1 << 20)))
    except OSError as e:
        print(f"refused: {e}; nothing was sent", file=sys.stderr)
        return 2
    try:
        session, token = speaking_as(required_workspace_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())), session, flags)
        answer = show(session, token, raw, len(paths))
    except Refused as why:
        print(str(why), file=sys.stderr)
        return 1
    except mail.FAILURES as e:
        return mail.failed(e, session, "run the same command again")
    if len(paths) > 1:
        print(f"showing {len(paths)} pictures" + (f": {' '.join(name.split())}" if name else ""))
    for p in answer["pictures"]:
        print(f"shown {p['id']} {p['width']}x{p['height']} until {_until(answer['expires_at'])}: {p['name']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
