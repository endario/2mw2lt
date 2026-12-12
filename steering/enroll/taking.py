#!/usr/bin/env python3
"""`taking.py <your session> <issue>`: say what you are taking, before a branch exists.

`taking.py <your session> branch [<name>]`: claim the branch you work on, by default the one this
checkout is on. A session in a linked worktree needs it: what it is observed to hold is the
project checkout's branch, and a gate is commissioned only on a branch its session holds
(doc 68 §11).

Work in another of the team's repositories names it: the issue as `<owner>/<name>#<n>`, the branch
as `branch <name> in <owner>/<name>` (#7517). The daemon binds nothing in a repository the team
does not hold.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
import os
import re

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from bind import Refused  # noqa: E402
from connect import speaker_flags, speaking_as  # noqa: E402
from door import display_reply, occurrence  # noqa: E402
from local_workspace import CheckoutUnnamed, checkout_branch, required_workspace_root  # noqa: E402


from verb_help import error, help_requested, script_help  # noqa: E402

REPOSITORY = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
ISSUE = re.compile(r"(?P<repo>[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100})#(?P<n>[0-9]{1,9})")


def main(argv: list[str]) -> int:
    if help_requested("taking", argv):
        print(script_help("taking", topic=argv[0] if len(argv) == 2 else None))
        return 0
    parsed = speaker_flags(argv)
    if parsed is None:
        return error("taking", "malformed speaker flags")
    flags, args = parsed
    card, repo = "", ""
    if "--card" in args:
        i = args.index("--card")
        if i + 1 >= len(args) or not re.fullmatch(r"[0-9a-f]{1,24}", args[i + 1]):
            return error("taking", "taking --card names a card id, as the cards read answers, or a unique prefix of one")
        card, args = args[i + 1], args[:i] + args[i + 2:]
    if not args or not args[0] or args[0].startswith("-") or any(c.isspace() for c in args[0]):
        return error("taking", "taking requires a session name")
    if len(args) == 5 and args[1] == "branch" and args[3] == "in":
        if not REPOSITORY.fullmatch(args[4]):
            return error("taking", "taking branch <name> in names a repository as <owner>/<name>")
        repo, args = args[4], args[:3]
    if len(args) in (2, 3) and args[1] == "branch":
        if len(args) == 3 and (not args[2] or args[2].startswith("-") or
                              any(c.isspace() for c in args[2]) or len(args[2]) > 200):
            return error("taking", "taking requires an issue number or branch")
        try:
            # bound: one local git read of the checkout's branch; a stall past it is said as git not answering
            name = args[2] if len(args) == 3 else checkout_branch(Path.cwd(), timeout=5)
        except CheckoutUnnamed as why:
            print(f"this checkout's branch cannot be read: {why}", file=sys.stderr)
            return 1
        if not name:
            print("this checkout is on no branch to claim", file=sys.stderr)
            return 1
        what = f"branch {name}"
    elif len(args) == 2 and args[1].removeprefix("#").isascii() and args[1].removeprefix("#").isdigit():
        what = args[1].removeprefix("#")
    elif len(args) == 2 and (issue := ISSUE.fullmatch(args[1])):
        repo, what = issue["repo"], issue["n"]
    else:
        return error("taking", "taking requires an issue number or branch")
    if card and not what.startswith("branch "):
        return error("taking", "taking --card names the card a branch claim binds")
    session = args[0]
    # bound: workspace lookup before a claim; a miss exits 'machine is busy' and nothing is claimed (#13007)
    ws = required_workspace_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()), timeout=2.0)
    import session_routes
    # The brain's ruling, 2026-10-08: no separate claim primitive on Go. A branch claim is an
    # announce, whose doing defaults to the executed card's title; an issue claim engages the
    # session on the issue's one live card when no session executes it, names the card and its
    # executor for the brain to place when one does, names the several and refuses, anchors the
    # one card the session executes that no anchor places (#9568), and only else declares a card
    # with resolves:<n>, this session its executor, whose id is the claim's own so a rerun after a
    # lost answer replays instead of minting a second card (#6846, #7188).
    import refusal as refusal_mod
    try:
        _, token = speaking_as(ws, session, flags)
    except Refused as why:
        print(str(why), file=sys.stderr)
        return 1
    try:
        if what.startswith("branch "):
            # A lost answer can only be rerun as a new announce, and the CLI takes no --retry:
            # no id is printed for one nobody can resend.
            candidates = session_routes.executing_cards(session, token, landed=bool(card))
            named = None
            if card:
                # A card id the platform prints is the wire id or a prefix of one: the session's own
                # cards decide between them, and more than one matching is named back, fully (#10543).
                hits = [c for c in candidates if str(c.get("id", "")).startswith(card)]
                if len(hits) > 1:
                    said = "; ".join(f"{c['id']} ({c['name']})" for c in hits)
                    print(f"ambiguous: {card} is a prefix of {len(hits)} live cards {session} executes — "
                          f"{said}; name one by more of its id", file=sys.stderr)
                    return 1
                named = hits[0] if hits else None
                if named is None:
                    said = "; ".join(f"{c['id']} ({c['name']})" for c in candidates) or "none it executes"
                    print(f"card {card} is no live card this session executes: {said}. Have the seat make "
                          f"it this session's executor (card_session {card} {session} executor), or name "
                          f"a card it does execute", file=sys.stderr)
                    return 1
            elif len(candidates) > 1:
                # Without a named card the claim binds to whichever card was engaged last, which
                # flips a branch between two cards' work (#5352): refuse naming both.
                said = "; ".join(f"{c['id']} ({c['name']})" for c in candidates)
                print(f"ambiguous: {session} executes {len(candidates)} live cards — {said}; name one "
                      f"with taking.py {session} branch {what.removeprefix('branch ').strip()} --card <id>",
                      file=sys.stderr)
                return 1
            reply = session_routes.announce_branch(session, token, what.removeprefix("branch ").strip(),
                                                   ws, occurrence(), card=named,
                                                   resolved=candidates[0] if candidates else None,
                                                   repo=repo or session_routes.card_repo(
                                                       session_routes.checkout(),
                                                       f"name its repository: taking branch {what.removeprefix('branch ').strip()} in <owner>/<name>", token))
        else:
            # A bare number and a branch are the checkout's this runs in, never the served root's (#11130).
            reply = session_routes.claim_issue(session, token, repo or session_routes.card_repo(
                session_routes.checkout(), f"name it with its repository: taking <owner>/<name>#{what}", token),
                                               int(what), occurrence())
    except ValueError as e:
        print(e if isinstance(e, session_routes.ConcludedClaim) else f"{e}: declare the work first, or give doing", file=sys.stderr)
        return 1
    except session_routes.Refused as e:
        said = session_routes.unrepairable(e, session) or (refusal_mod.use("taking", str(e)) if session_routes.settled(e)
                                              else refusal_mod.retry(str(e)))
        reply = said
    except session_routes.Unsent as e:
        reply = refusal_mod.retry(str(e))
    print(display_reply(reply))
    return 0 if not reply.startswith("REJECTED") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
