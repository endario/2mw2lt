#!/usr/bin/env python3
"""`seat_section.py [--holds] [--provider <harness>] [--provider-session <id>]`: the standing
rulings a session reads while it holds the seat (#4551, step 3), and the owner's live manual burns
(#11413).

Exits 0 with the text when this session holds the seat, 1 with nothing when it does not, and 3 when
it cannot tell: a caller keeps what it last had rather than drop the rulings over a door that did
not answer. The plugin's module places the text in the brain's system prompt; any harness can print
it. What the rulings are is the knowledge's: the active decisions the daemon serves at `/knowledge/units`.
The burns are each account `/accounts` lists with a live manual-burn route, by name and end: the
section is read again only when the seat changes hands or the session compacts, so it names only
what holds for a burn's whole life. After the rulings come the instructions of the rooms the brain
posts in (the instructions design, decision 4): `/rooms` names each room carrying a revision, and
each one's text is read from its instructions route. `--holds` answers only whether this session
holds the seat, printing nothing, for a caller that keeps the text it has.
"""
from __future__ import annotations

import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import accounts  # noqa: E402
import connect  # noqa: E402
from verb_help import error, help_requested, script_help  # noqa: E402

HEADING = (
    "# Standing rulings while this session holds the seat\n"
    "These decisions are the workspace's knowledge: each binds the brain while it holds the seat. Read one in full with\n"
    "`rest.py /knowledge/units/<id>`, which names its file."
)


BURNS_HEADING = (
    "## The owner's live manual burns\n"
    "The owner asked for each of these accounts to be spent before its end. Keep ready, authorized work\n"
    "on it, and say when nothing fits; the snapshot says what each has placed.")
BURNS_UNREAD = "The owner's live manual burns could not be read: the snapshot names them."

INSTRUCTIONS_HEADING = (
    "## The instructions of the rooms you post in\n"
    "A room's instructions bind every post you make there, read in order: the product's notice for the room's kind,\n"
    "then its channel account's text, then the room's own. `room_post` names their revision; `instructions-changed`\n"
    "means they moved: read them again and write the post again."
)
INSTRUCTIONS_UNREAD = "The instructions of the rooms could not be read: read a room with `room_read` before you post in it."
INSTRUCTIONS_TOO_LONG = (
    "Their texts together are too long to carry here: read each with `room_read` (`instructions: true`)\n"
    "before you post in it."
)
# INSTRUCTIONS_CAP bounds the texts the part carries, in characters. Past it the part names each room and
# its revision, and says to read the text with room_read: two texts at the wire's 4,000 bytes fit under it.
INSTRUCTIONS_CAP = 8_000


def compose(units: list[dict], burns: list[str] | None = (), instructions: str | None = None) -> str:
    """The section: the knowledge's active decisions, by title and id, in id order; then the instructions
    of the rooms, where a caller read them (instructions_part); then the live burns, none when there are
    none, and a line saying so when they were not read."""
    decisions = sorted((u for u in units if u.get("kind") == "decision" and u.get("status") == "active"),
                       key=lambda u: str(u.get("id")))
    lines = [HEADING, "", *(f"- {u.get('title')} ({u.get('id')})" for u in decisions)]
    if instructions:
        lines += ["", instructions]
    if burns is None:
        lines += ["", BURNS_UNREAD]
    elif burns:
        lines += ["", BURNS_HEADING, "", *(f"- {b}" for b in burns)]
    return "\n".join(lines)


def instructed(items: list[dict]) -> list[dict]:
    """The rooms whose instructions bind a post there — those carrying a revision — by name, then id."""
    return sorted((r for r in items if isinstance(r, dict) and r.get("instructions_revision")),
                  key=lambda r: (str(r.get("name")), str(r.get("id"))))


def instructions_part(rooms: list[dict] | None, reads: dict[str, dict | None] | None) -> str:
    """The part after the rulings, as the brain reads it: each kind's notice once, each channel account's
    text once, then each room with its own text, by name and id, with its revision and which notice and
    account it takes, so a brain in many rooms of one account reads that account's text once. When the
    texts together would pass INSTRUCTIONS_CAP, the part names each room and revision and says to read
    the text with room_read. rooms is None when they could not be read, and reads holds each room's
    instructions by wire id, None for one that could not be."""
    if rooms is None:
        return INSTRUCTIONS_UNREAD
    named = instructed(rooms)
    if not named:
        return ""
    lines = [INSTRUCTIONS_HEADING, ""]
    notices: dict[str, str] = {}
    accounts: dict[str, str] = {}
    own: list[tuple[dict, str]] = []
    for room in named:
        read = (reads or {}).get(room["id"])
        which: list[str] = []
        if read is None:
            which.append("its instructions could not be read")
        else:
            for layer in read.get("layers") or []:
                number, source, text = layer.get("layer"), str(layer.get("source")), str(layer.get("text") or "")
                if number == 1:
                    notices.setdefault(source, text)
                    which.append(f"the product's notice for a {source} room")
                elif number == 2:
                    accounts.setdefault(source, text)
                    which.append(f"the text of channel account {source}")
                elif number == 3:
                    own.append((room, text))
                    which.append("its own text")
        # The revision named is the one the text printed was read at. The list's is a moment older: a
        # write landing between the two moves the room, and a post naming the list's is refused for it.
        revision = room["instructions_revision"] if read is None else str(read.get("revision") or "")
        lines.append(f"- {room.get('name')} ({room['id']}): revision {revision}; takes " + ", ".join(which))
    carried = [(f"### The product's notice for a {kind} room", text) for kind, text in sorted(notices.items())]
    carried += [(f"### The instructions of channel account {wire}", text) for wire, text in sorted(accounts.items())]
    carried += [(f"### {room.get('name')} ({room['id']})", text) for room, text in own]
    if not any(text for _, text in carried):
        return "\n".join(lines)
    if sum(len(text) for _, text in carried) > INSTRUCTIONS_CAP:
        return "\n".join([*lines, "", INSTRUCTIONS_TOO_LONG])
    for heading, text in carried:
        lines += ["", heading, "", text]
    return "\n".join(lines)


def _moment(text: object) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else None


def live_burns(items: list[dict], now: datetime) -> list[str]:
    """Each listed account with a manual-burn route that has not ended, as `<name> until <end>`, by
    name."""
    out = []
    for a in items:
        for route in a.get("incentives") or []:
            until = _moment(route.get("until"))
            if route.get("trigger") == "manual-burn" and until is not None and until > now:
                out.append(f"{accounts.shown(a)} until {route.get('until')}")
                break
    return sorted(out)


NO_KNOWLEDGE = "no-knowledge-units"


def knows_nothing(why: BaseException) -> bool:
    """Whether Go refused a knowledge read because the workspace holds none: no tracks document names
    an index, as in a workspace with no lanes. That is an empty answer, never an unread one."""
    return getattr(why, "code", None) == NO_KNOWLEDGE


def go_read(path: str, flags: dict[str, str], empty: dict | None = None) -> tuple[str, dict] | None:
    """(This session's name, Go's answer to `path` on its own carrier); None when the read did not
    answer. `empty` is what a refusal that the workspace holds no knowledge reads as."""
    import door
    import session_routes
    ws = None
    try:
        # bound: workspace lookup inside hooks that catch SystemExit; a miss records it and the section reads as unavailable
        ws = connect.required_workspace_root(connect.project_dir(), timeout=2.0)
        session, token = connect.own_enrolment(ws, connect.provider_session(flags))
        return session, session_routes.get(path, token)
    except (connect.Refused, session_routes.Refused, session_routes.Unsent) as why:
        if empty is not None and knows_nothing(why) and ws is not None:
            return session, empty
        door.record("seat_section", f"{path} was not read: {why}", ws)
        return None


def holds(flags: dict[str, str]) -> bool | None:
    got = go_read("/seat", flags)
    if got is None or "holder" not in got[1]:
        return None
    return got[1]["holder"] == got[0]


def units(flags: dict[str, str]) -> list[dict] | None:
    got = go_read("/knowledge/units", flags, empty={"items": []})
    items = got[1].get("items") if got else None
    return items if isinstance(items, list) else None


def rooms(flags: dict[str, str]) -> list[dict] | None:
    """The rooms the brain can read, every page of them, each with its instructions' revision where it
    has any; None when they did not answer."""
    listed: list[dict] = []
    cursor = ""
    while True:
        path = "/rooms" + (f"?{urllib.parse.urlencode({'cursor': cursor})}" if cursor else "")
        got = go_read(path, flags)
        page = got[1] if got else None
        if not isinstance(page, dict) or not isinstance(page.get("items"), list):
            return None
        listed.extend(page["items"])
        cursor = page.get("next") or ""
        if not cursor:
            return listed


def instructions(flags: dict[str, str], room: str) -> dict | None:
    """One room's instructions, as its route answers them; None when they did not answer."""
    got = go_read(f"/rooms/{room}/instructions", flags)
    return got[1] if got else None


def burns(flags: dict[str, str]) -> list[str] | None:
    got = go_read("/accounts", flags)
    items = got[1].get("items") if got else None
    return live_burns(items, datetime.now(timezone.utc)) if isinstance(items, list) else None


def main(argv: list[str]) -> int:
    # 1 means a session that does not hold the seat, and its rulings are dropped on it; a failure
    # nobody foresaw, which Python would also end with 1, is unknown instead.
    try:
        return _main(argv)
    except Exception as e:
        print(f"seat_section: could not tell ({type(e).__name__}: {e})", file=sys.stderr)
        return 3


def _main(argv: list[str]) -> int:
    if help_requested("seat_section", argv):
        print(script_help("seat_section"))
        return 0
    flags: dict[str, str] = {}
    rest_args = list(argv)
    only_holds = "--holds" in rest_args
    if only_holds:
        rest_args.remove("--holds")
    for flag in connect.SPEAKER_FLAGS:
        if flag in rest_args:
            i = rest_args.index(flag)
            if i + 1 >= len(rest_args):
                return error("seat_section", f"{flag} requires a value")
            flags[flag] = rest_args[i + 1]
            del rest_args[i:i + 2]
    if rest_args:
        return error("seat_section", f"unexpected arguments: {' '.join(rest_args)}")
    held = holds(flags)
    if held is None:
        print("seat_section: the door did not say whether this session holds the seat", file=sys.stderr)
        return 3
    if not held:
        return 1
    if only_holds:
        return 0
    found = units(flags)
    if found is None:
        print("seat_section: the knowledge units did not answer", file=sys.stderr)
        return 3
    listed = rooms(flags)
    named = instructed(listed or [])
    reads = {room["id"]: instructions(flags, room["id"]) for room in named} if listed is not None else None
    part = instructions_part(listed, reads)
    print(compose(found, burns(flags), part or None))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
