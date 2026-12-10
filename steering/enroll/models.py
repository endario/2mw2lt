#!/usr/bin/env python3
"""`models.py [--provider <harness>] [--provider-session <id>] <session> show [--json]`: the models a
session may name, as the registry's view tells every member (#10142 slice 6, decision 10).

`show` reads `GET /registry/view` on the session's own enrolment and prints each rung of the
platform ladder, legendary first, with the models the view rates there and, for a model a brain is
routed on, each harness and the levels it is launched at. A routed model the ladder does not rate is
printed under `unrated`. `--json` prints the view's answer as it came. Coordination resolves the
ladder's selectors; this client only prints what the view says.

A refusal prints its check and what to do about it, as rest.py does, and exits 1.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
import http.client
import json
import re
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parent))
import connect  # noqa: E402
import door  # noqa: E402
import rest  # noqa: E402
from verb_help import error, help_requested, script_help  # noqa: E402

# The platform ladder's rungs, highest first (coordination/internal/ladder.Rungs).
RUNGS = ("legendary", "epic", "rare", "uncommon")
UNRATED = "unrated"


def malformed(view: object) -> str | None:
    """What in the view's answer this client cannot read, or None when it reads the whole of it."""
    if not isinstance(view, dict):
        return "the answer is not an object"
    routes, rungs = view.get("routes"), view.get("rungs")
    if not isinstance(routes, list):
        return "it has no routes list"
    if not isinstance(rungs, dict) or not all(isinstance(r, str) for r in rungs.values()):
        return "it has no rungs object of model to rung"
    for route in routes:
        if not (isinstance(route, dict) and isinstance(route.get("harness"), str)
                and isinstance(route.get("model"), str) and isinstance(route.get("efforts"), list)
                and all(isinstance(e, str) for e in route["efforts"])):
            return f"a route is not a harness, a model and its levels: {route!r}"
    return None


def render(view: dict) -> list[str]:
    """The view by rung: each rung's models in name order, a routed model's harnesses and levels
    beneath it, then the routed models no rung holds. A rung this client does not know is printed
    after the four it does, so no model the view rates goes unshown."""
    routed: dict[str, list[dict]] = {}
    for route in view["routes"]:
        routed.setdefault(route["model"], []).append(route)
    rungs: dict[str, str] = view["rungs"]
    lines: list[str] = []

    def models(heading: str, names: list[str]) -> None:
        lines.append(heading)
        if not names:
            lines.append("  none")
        for name in names:
            lines.append(f"  {name}")
            lines.extend(f"    {r['harness']}: {', '.join(r['efforts'])}" for r in routed.get(name, []))

    for rung in (*RUNGS, *sorted(set(rungs.values()) - set(RUNGS))):
        models(rung, sorted(m for m, r in rungs.items() if r == rung))
    if unrated := sorted(m for m in routed if m not in rungs):
        models(UNRATED, unrated)
    return lines


def main(argv: list[str], stdin) -> int:  # noqa: ARG001 — no caller hands a bearer on stdin
    if help_requested("models", argv):
        print(script_help("models", topic=argv[0] if len(argv) == 2 else None))
        return 0
    parsed = connect.speaker_flags(argv, switches=("--json",))
    if parsed is None:
        return error("models", "malformed speaker flags")
    flags, args = parsed
    if args.count("--json") + ("--json" in flags) > 1:
        return error("models", "--json may appear once")
    as_json = flags.pop("--json", None) is not None or "--json" in args
    args = [a for a in args if a != "--json"]
    if len(args) != 2 or args[1] != "show":
        return error("models", "models requires a session and show")
    session = args[0]
    if not session or session.startswith("-") or re.search(r"\s", session):
        return error("models", "models requires a session name")
    base = door.door_url()
    if door.split(base)[1] is None:
        print("this workspace's door names no workspace; set STEERING_DOOR to …/<team>/<workspace>", file=sys.stderr)
        return 2
    try:
        # bound: the same lookup budget as rest.py's own workspace read
        ws = connect.required_workspace_root(connect.project_dir(), timeout=2.0)
        _, token = connect.speaking_as(ws, session, flags)
    except connect.Refused as why:
        print(f"no enrolment to read the view on: {why}", file=sys.stderr)
        return 1
    try:
        status, answer = rest.fetch(f"{base}/api/v1/registry/view", token)
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
        print(f"the door at {base} did not answer: {e}", file=sys.stderr)
        return 1
    if not isinstance(answer, dict):
        print(f"{status} the door answered something that is not an object", file=sys.stderr)
        return 1
    if not 200 <= status < 300:
        print(rest.refusal_line(status, answer), file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps(answer, indent=2))
        return 0
    if why := malformed(answer):
        print(f"the registry view's answer is not one this client reads: {why}; "
              + rest.REMEDY_ADVICE["update-plugin"], file=sys.stderr)
        return 1
    print("\n".join(render(answer)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdin))
