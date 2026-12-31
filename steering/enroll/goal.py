#!/usr/bin/env python3
"""`goal.py --lease [--provider <harness> --provider-session <id>] …`: the seat's goal writes. `open`,
`propose` and the marks each send one event of a goal that keeps itself current, in one command."""
from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import quote

sys.path.append(str(Path(__file__).resolve().parents[1]))
import os  # noqa: E402
import re  # noqa: E402

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import door  # noqa: E402
from verb_help import help_requested, script_help  # noqa: E402

USAGE = """usage: goal.py --lease open "<the goal, one everyday sentence>" --said "<the owner's words>" [the work] [--day <YYYY-MM-DD>] [--park <goal>]
       goal.py --lease propose "<the goal>" [the work] [--day <YYYY-MM-DD>]
       goal.py --lease start <goal> --said "<the owner's words>" [--day <YYYY-MM-DD>]
       goal.py --lease park|resume|drop|done|not-yet <goal> --said "<the owner's words>"
       goal.py --lease day <goal> <YYYY-MM-DD> --said "<the owner's words>"
       goal.py --lease show <goal> <url> ["<what to try>"]
       goal.py --lease reason <goal> "<why it is late, one sentence>"

       The work is what the goal's day is forecast from: --issue [<owner>/<name>#]<n>, which takes the
       unfinished cards that resolve or advance it, --card <id>, or --size S|M|L|XL where there is no
       card yet. With none of them the refusal names cards whose names share the goal's words. A
       goal is its id or the start of one. --zone <Area/City> is the owner's time zone, this
       machine's unless it keeps UTC. --retry=<id> resends a write whose answer was lost."""

# The event each word writes. The seat's own are show and reason; the others quote the owner.
MARKS = {"start": "opened", "park": "parked", "resume": "resumed", "drop": "dropped", "done": "done", "not-yet": "not-yet",
         "day": "day", "show": "shown", "reason": "reason"}
NAME_THE_ISSUE = "name the issue as --issue <owner>/<name>#<n>, or run this in a checkout of that repository"
ISSUE = re.compile(r"^(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#?([1-9][0-9]*)$")


def main(argv: list[str]) -> int:
    if help_requested("goal", argv, bare=False):
        print(script_help("goal"))
        return 0
    if argv[:1] != ["--lease"]:
        print(USAGE, file=sys.stderr)
        return 2
    import connect
    import lease as lease_mod
    parsed = connect.speaker_flags(argv[1:])
    if parsed is None:
        print(USAGE, file=sys.stderr)
        return 2
    flags, rest = parsed
    try:
        held = lease_mod.held(flags)
    except ValueError as why:
        print(f"refused: {why}", file=sys.stderr)
        return 2
    if held is None:
        print(lease_mod.NONE, file=sys.stderr)
        return 1
    import session_routes
    try:
        rest, retry = door.retry_args(rest)
        if rest[:1] in (["open"], ["propose"]):
            return opening(held, rest[0], rest[1:], retry)
        if rest[:1] and rest[0] in MARKS:
            return mark(held, rest[0], rest[1:], retry)
    except ValueError as why:
        print(f"refused: {why}", file=sys.stderr)
        return 2
    except session_routes.NotSeated as why:
        print(f"refused: this session does not hold the seat ({why})")
        return 1
    except (session_routes.Refused, session_routes.Unsent) as why:
        print(f"refused: the goal could not be read ({why})")
        return 1
    print(USAGE, file=sys.stderr)
    return 2


def _options(rest: list[str], names: tuple[str, ...], repeated: tuple[str, ...] = ()) -> tuple[dict, list[str]]:
    """The named options of rest, each taking one value, and the words left over in order."""
    found: dict = {name: [] for name in repeated}
    left = []
    words = iter(rest)
    for word in words:
        if word in names or word in repeated:
            value = next(words, None)
            if value is None:
                raise ValueError(f"{word} takes a value")
            if word in repeated:
                found[word].append(value)
            elif word in found:
                raise ValueError(f"{word} is given twice")
            else:
                found[word] = value
        else:
            left.append(word)
    return found, left


def machine_zone(environ=os.environ, localtime: str = "/etc/localtime") -> str:
    """This machine's time zone by name, empty where it keeps UTC or none it can name: a server's clock
    says nothing of where the owner is."""
    zone = environ.get("TZ", "").removeprefix(":")
    if not zone:
        _, found, zone = os.path.realpath(localtime).partition("zoneinfo/")
        zone = zone if found else ""
    return zone if "/" in zone and not zone.startswith("Etc/") else ""


def _zone(opts: dict) -> str:
    if zone := opts.get("--zone") or machine_zone():
        return zone
    raise ValueError("this machine does not say where the owner is; add --zone <Area/City>, such as Asia/Singapore")


def _issues(named: list[str], token: str) -> list[dict]:
    import session_routes
    found = [ISSUE.match(item) for item in named]
    if None in found:
        raise ValueError(f"--issue {named[found.index(None)]!r} is not [<owner>/<name>#]<n>")
    # A bare number is the issue of the checkout this runs in, as a card's is (#11130).
    here = session_routes.card_repo(session_routes.checkout(), NAME_THE_ISSUE, token) if any(not m[1] for m in found) else ""
    return [{"repo": m[1] or here, "n": int(m[2])} for m in found]


def opening(held: dict, verb: str, rest: list[str], retry: str | None) -> int:
    opts, left = _options(rest, ("--said", "--size", "--day", "--zone", "--park"), ("--issue", "--card"))
    if len(left) != 1:
        raise ValueError(f"{verb} takes the goal as one quoted sentence")
    if verb == "propose" and ("--said" in opts or "--park" in opts):
        raise ValueError("a proposal is not the owner's word yet: leave --said and --park out")
    try:
        issues = _issues(opts["--issue"], held["token"])
    except LookupError as why:
        raise ValueError(str(why)) from None
    body = {"title": left[0], "zone": _zone(opts), "said": opts.get("--said"), "issues": issues, "cards": opts["--card"],
            "size": opts.get("--size"), "day": opts.get("--day"), "propose": verb == "propose",
            "park": _standing(held["token"], opts["--park"])["id"] if "--park" in opts else None}
    return _send(held, "/goals/open", {k: v for k, v in body.items() if v}, retry)


def mark(held: dict, verb: str, rest: list[str], retry: str | None) -> int:
    opts, left = _options(rest, ("--said", "--seq") + {"start": ("--day", "--zone"), "day": ("--zone",)}.get(verb, ()))
    most = {"day": 2, "reason": 2, "show": 3}.get(verb, 1)
    if not {"show": 2}.get(verb, most) <= len(left) <= most:
        raise ValueError(f"{verb} is not given its words; goal.py --help shows its form")
    if not opts.get("--seq", "1").isdecimal():
        raise ValueError(f"--seq {opts['--seq']!r} is not a number")
    goal = _standing(held["token"], left[0])
    body = {"seq": int(opts["--seq"]) if "--seq" in opts else goal["standing"]["seq"], "kind": MARKS[verb], "said": opts.get("--said")}
    if verb == "day":
        body |= {"day": left[1], "zone": opts.get("--zone") or goal["standing"]["zone"]}
    elif verb == "start":
        body |= {"zone": opts.get("--zone") or goal["standing"]["zone"], "day": opts.get("--day")}
    elif verb == "reason":
        body |= {"note": left[1]}
    elif verb == "show":
        body |= {"url": left[1], "note": left[2] if len(left) > 2 else None}
    return _send(held, f"/goals/{goal['id']}/marks", {k: v for k, v in body.items() if v or k == "seq"}, retry)


def _standing(token: str, named: str) -> dict:
    """The one goal an id or the start of one names, with where it stands."""
    import session_routes
    found, after = [], None
    while True:
        page = session_routes.get("/goals" + (f"?next={quote(after)}" if after else ""), token)
        found += [g for g in page.get("goals") or [] if g["id"].startswith(named.lower())]
        after = page.get("next")
        if not after:
            break
    if len(found) != 1:
        raise ValueError(f"{len(found) or 'no'} goal{'s' if len(found) > 1 else ''} here start{'' if len(found) > 1 else 's'} with {named}")
    return found[0]


def _send(held: dict, path: str, body: dict, retry: str | None) -> int:
    import lease as lease_mod
    import refusal
    import session_routes
    key = retry or door.occurrence()
    print(f"command id {key}", file=sys.stderr)
    # A mark is sent again after the event it was first sent after, or it would be another mark.
    again = f"--retry={key}" + (f" --seq {body['seq']}" if "seq" in body else "")
    try:
        answer = session_routes.write(path, body, session_routes._own_key("seat.goal", held["session"], key),
                                      session_routes.SESSION_CARRIER, held["token"])
    except session_routes.Unsent as e:
        print(refusal.retry(str(e)))
        print(f"if this write may have been made, resend it with {again}", file=sys.stderr)
        return 1
    except session_routes.Refused as e:
        if not session_routes.settled(e):
            print(refusal.retry(str(e)))
            print(f"if this write may have been made, resend it with {again}", file=sys.stderr)
        elif (said := session_routes.unrepairable(e, held["session"])) is not None:
            print(said)
        elif e.code in lease_mod.SEAT_LOST or e.code == "seat-required":
            print(f"refused: this session does not hold the seat ({e.code})")
        else:
            print(e if refusal.titled(e) else refusal.answered("goal", e))
            if e.code == "goal-work-unknown":
                print("\n".join(_named(held["token"], str(e))))
        return 1
    print(stands(answer))
    return 0


def _named(token: str, refused: str) -> list[str]:
    import session_routes
    lines = []
    for wire in re.findall(r"\b[0-9a-f]{24}\b", refused):
        try:
            lines.append(f"  --card {wire}  {session_routes.get(f'/cards/{wire}', token)['card']['name']}")
        except (session_routes.Refused, session_routes.Unsent, KeyError):
            lines.append(f"  --card {wire}")
    return lines


def stands(answer: dict) -> str:
    """A goal's standing after a write, for the brain to read back to the owner."""
    s = answer["standing"]
    late = s["days"]
    when = "on time" if late == 0 else f"{abs(late)} day{'s' if abs(late) != 1 else ''} {'late' if late > 0 else 'ahead'}"
    first = f", first agreed {s['first_day']}" if s["first_day"] != s["day"] else ""
    lines = [f"goal {answer['id']}: {answer['title']}", f"  {s['state']}, {s['day']} {s['zone']}{first}, {when}"]
    lines += [f"  in another workspace: {p['card']}" for p in s["pieces"] if p.get("workspace")]
    lines += [f"  {'live' if p.get('live_at') else 'merged' if p.get('merged_at') else 'to do'}: {p['card']} {p['name']}" for p in s["pieces"] if not p.get("workspace")]
    if answer.get("alike"):
        lines.append("  these may belong too; add one with: card.py --lease link <card> part-of <goal> <why>")
        lines += [f"    {a['card']} {a['name']}" for a in answer["alike"]]
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
