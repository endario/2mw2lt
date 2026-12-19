#!/usr/bin/env python3
"""`verb.py <verb> <session> <text>`: put a status verb on the board, from any node.

The board verbs are a session's own and the door admits them from the node the session enrolled
from, which is what makes this a client rather than a request to run one somewhere else.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from door import display_reply, occurrence, OCCURRENCE  # noqa: E402
import ack  # noqa: E402
from local_workspace import Budget, LOCAL_READ_SECONDS, LocalReadTimeout, checkout_leftovers, workspace_root  # noqa: E402

# `recommend:` and `ask:` share the session-owned status path and door admission. `say:` remains
# deliberately absent — it is speech routed by `say.py`.
VERBS = ("announce", "blocked", "wait", "done", "recommend", "ask", "join")
# `wait: <session> cancel <wait id>`: the session ends one of its own open waits.
WAIT_CANCEL = re.compile(r"cancel (?P<id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")
# `wait: <session> --card <card> for ...`: the card the wait is for, which a session executing
# several names (doc 200 D8).
WAIT_CARD = re.compile(r"--card (?P<card>[0-9a-f]{1,24}) (?P<rest>.+)", re.S)


# What can move a block (protocol.BlockedBy): a blocked names one, or Go refuses it unless the
# session's own pipeline is in flight, when it answers with the wait it holds instead.
BLOCKED_BY = ("person", "decision", "access", "card")


def wait_card(text: str) -> tuple[str | None, str | None]:
    """The card a wait or a blocked names and the word without it; (None, text) when it names
    none, and (None, None) for a `--card` that names no card."""
    if text != "--card" and not text.startswith("--card "):
        return None, text
    m = WAIT_CARD.fullmatch(text)
    return (m["card"], m["rest"]) if m else (None, None)


def invocation() -> str:
    """How to spell this script for somebody who is not in its directory."""
    return help_invocation("verb", None)


def line(verb: str, session: str, text: str) -> str:
    """The verb line as it is written down: without the token, which `signed` adds only at the
    moment of sending, so the outbox never holds a credential."""
    return f"{verb}: {session} {text}".strip()


def signed(sent: str, session: str, ws: Path | None) -> str:
    """`sent` with the session's own token after its name, where the door proves who wrote the row
    (doc 131 §5). A session with no stored token sends it unsigned, and the door's refusal says
    to connect."""
    if ws is None:
        return sent
    try:
        token = json.loads(ack.token_path(ws, session).read_text())["token"]
    except (OSError, ValueError, KeyError):
        return sent
    verb, _, rest = sent.partition(": ")
    name, _, text = rest.partition(" ")
    if name != session or not ack.valid_token(token):
        return sent
    return f"{verb}: {session} token {token} {text}".strip()


def _workspace() -> Path | None:
    """The workspace whose stored token this session's writes are sent on. None only outside any
    checkout; a lookup that could not be made raises."""
    try:
        return workspace_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()), timeout=LOCAL_READ_SECONDS)
    except LocalReadTimeout as e:
        raise SystemExit(str(e)) from None
    except subprocess.CalledProcessError as e:
        if "not a git repository" not in (e.stderr or "") or os.environ.get("CLAUDE_PROJECT_DIR"):
            raise
        return None


from verb_help import _invocation as help_invocation, error, help_requested, script_help  # noqa: E402

# An announce on Go: a branch in another of the team's repositories names it (#7517). A --card
# binds the word to that card without a branch (doc 203 D2), and `as` is optional beside one, as
# the due read's runnable line spells it.
ANNOUNCE = re.compile(r"(?:--card (?P<card>[0-9a-f]{1,24}))?"
                      r"(?:\s*as (?P<agent>\S+/\S+)(?: on (?P<branch>\S+)(?: in (?P<repo>[^/\s]+/[^/\s]+))?)?)?"
                      r"(?:\s+doing (?P<work>.+))?")


def _marked_orphans(budget: Budget) -> list[str]:
    """A snapshot while the turn is running. A launch marker is required even
    for a process adopted by init or the login's systemd. No process is signalled."""
    marker = os.environ.get("STEERING_SESSION_MARKER")
    if not marker:
        return ["The process check needs a launch marker"]
    listing = budget.run(["/bin/ps", "-A", "-o", "pid=,ppid=,uid="], "process snapshot",
                         capture_output=True, text=True)
    if listing.returncode or not listing.stdout.strip():
        return ["The process check was unavailable"]

    # A /proc read can stall in the kernel. As for the workspace lookup,
    # a daemon reader cannot keep the verb alive past its remaining budget.
    import threading
    result = []

    def read():
        try:
            result.append(_adopted_pids(listing.stdout, marker, budget))
        except Exception:
            # A thread traceback could expose the very evidence we omit.
            result.append(["The process check was incomplete"])

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(budget.left("adopted processes"))
    return result[0] if result else ["The process check was incomplete"]


def _adopted_pids(table: str, marker: str, budget: Budget) -> list[str]:
    import local_workspace
    parents = {}
    own = set()
    for line in table.splitlines():
        pid, parent, uid = map(int, line.split())
        parents[pid] = parent
        if pid > 1 and uid == os.geteuid():
            own.add(pid)
    # The running harness may itself have been adopted.
    chain = set()
    pid = os.getpid()
    while pid > 1 and pid not in chain:
        chain.add(pid)
        pid = parents.get(pid, 0)
    found = []
    incomplete = False
    # Mirror machine/internal/agent/strays.go's adopted check. This
    # classification only selects candidates for the exact marker check.
    adopters = {1: True}
    for pid, parent in parents.items():
        if pid not in own or pid in chain:
            continue
        try:
            if parent not in adopters:
                if sys.platform != "linux" or parent not in own:
                    continue
                budget.left("adopting parent")
                argv = local_workspace.process_argv(parent)
                if not argv:
                    incomplete = True
                adopters[parent] = bool(argv and os.path.basename(argv[0]) == "systemd")
            if not adopters[parent]:
                continue
            if len(found) >= 12:
                incomplete = True
                break
            budget.left("marked process")
        except LocalReadTimeout:
            incomplete = True
            break
        env = local_workspace.process_env(pid)
        if env is None:
            incomplete = True
        elif env.get("STEERING_SESSION_MARKER") == marker:
            found.append(str(pid))
    notes = []
    if found:
        notes.append("Adopted processes still carry this launch marker (pids " + ", ".join(found) + ")")
    if incomplete:
        notes.append("The process check was incomplete")
    return notes


def _done_snapshot() -> None:
    """Advisory and local. A probe failure cannot undo a registered status."""
    stream = sys.stderr
    if stream is None:
        return  # print(file=None) would disclose the snapshot on stdout
    budget = Budget(min(LOCAL_READ_SECONDS, 2.0), "the local snapshot timed out")
    try:
        notes = checkout_leftovers(Path.cwd(), budget)
    except Exception:
        # Never echo argv, paths, environment or a probe's error text.
        notes = ["The local checkout check was unavailable"]
    try:
        notes.extend(_marked_orphans(budget))
    except Exception:
        notes.append("The process check was unavailable")
    try:
        for note in notes:
            print(f"{note}.", file=stream, flush=True)
    except (OSError, ValueError):
        # A full, broken or closed diagnostic stream cannot retract done.
        return


def _on_go(ws: Path, verb: str, session: str, text: str, retry_id: str | None) -> int:
    """A board verb on a Go workspace: the fields its route names, on the session's carrier, under
    the invocation's occurrence id. An announce may give no doing and take the card it executes'
    title, the brain having ruled there is no separate claim primitive (2026-10-08)."""
    import json as _json
    import refusal
    import session_routes
    try:
        token = _json.loads(ack.token_path(ws, session).read_text())["token"]
    except (OSError, ValueError, KeyError):
        print(f"no stored token for {session}: /2mw2lt:connect first", file=sys.stderr)
        return 1

    if verb == "join":
        return _join_on_go(session, token, text, retry_id)

    def said(run, key: str | None = None):
        """`run`'s answer, with Go's refusal said: a settled one names the verb's remedy, an
        unsettled one is sent again under the id. `False` when the refusal was said and nothing
        came back to act on; the answer itself, `None` included, otherwise. A write under `key`
        that may have been registered unanswered ends with its resend, last on stdout (#3303)."""
        try:
            return run()
        except session_routes.Refused as e:
            unsure = not session_routes.settled(e)
            print(display_reply(session_routes.unrepairable(e, session) or (refusal.retry(str(e)) if unsure else refusal.answered(verb, e))), file=sys.stderr)
            multi = {
                # A done or a wait is one card's (doc 199 §3, doc 200 D8), and a word's own card is
                # named back when a prefix its cards share answers several (#10543): Go names each.
                "done-card-required": ("say done for the one whose part is finished",
                                       f'verb.py done {session} --card <id> "<result>"'),
                "wait-card-required": ("name the card the wait is for", f"verb.py wait {session} --card <id> for ..."),
                "announce-card-required": ("name the card the word is about",
                                           f'verb.py announce {session} --card <id> doing "<work>"'),
                "blocked-card-required": ("name the card that blocks it",
                                          f'verb.py blocked {session} --card <id> on person|decision|access|card "<what>"'),
            }
            if e.code == "blocked-names-nothing":
                # Blocked is for what someone else must move (the owner's ruling, 2026-12-07).
                print("not filed: blocked names who or what outside your work must move first:\n"
                      f'  verb.py blocked {session} on person|decision|access|card "<what>"\n'
                      f"waiting on your own review, run or merge is a wait (verb.py wait {session} for verdict <pr>, "
                      "for merged <pr>), and work still to do is carried on, not blocked", file=sys.stderr)
            if e.code in multi:
                cards = "\n".join(f"  {c}" for c in e.detail.split("; ") if c) or "  (see connect's card: line)"
                act, form = multi[e.code]
                print(f"this session holds more than one card; {act}:\n{cards}\n  {form}", file=sys.stderr)
        except session_routes.Unsent as e:
            unsure = True
            print(display_reply(refusal.retry(str(e))), file=sys.stderr)
        if unsure and key:
            print(f"if it may have been registered, resend with --retry={key}")
        return False

    body: dict = {}
    if verb == "announce":
        m = ANNOUNCE.fullmatch(text)
        if m is None or (m["agent"] is None and m["card"] is None and m["work"] is None):
            print("malformed announce: [--card <id>] [as <harness>/<account>] [on <branch> [in <owner>/<name>]] [doing <text>]",
                  file=sys.stderr)
            return 1
        # A branch in another of the team's repositories names it; the origin of the checkout this
        # runs in otherwise, never the served root's (#11130).
        repo = m["repo"] or (session_routes.card_repo(session_routes.checkout(),
                                                      f"name its repository: on {m['branch']} in <owner>/<name>", token)
                             if m["branch"] else "")
        harness, _, account = (m["agent"] or "").partition("/")
        doing = (m["work"] or "").strip()
        if m["branch"]:
            # The branch claim: the announce takes the card's title as its doing, a doing with no
            # card declares the card first, and what bound, or why nothing did, is said. A named
            # card is the session's own when one of its cards answers the prefix, Go's to judge else.
            card = None
            if m["card"]:
                hits = said(lambda: [c for c in session_routes.executing_cards(session, token, landed=True)
                                     if str(c.get("id", "")).startswith(m["card"])])
                if hits is False:
                    return 1
                card = hits[0] if len(hits) == 1 else {"id": m["card"], "name": doing}
                if not (doing or card["name"]):
                    print(f"announce carries no doing, and no live card of this session's answers {m['card']} "
                          "to take it from: declare the work first, or give doing", file=sys.stderr)
                    return 1
            key = retry_id or occurrence()
            print(f"id {key}", file=sys.stderr)
            try:
                answer = said(lambda: session_routes.announce_branch(
                    session, token, m["branch"], ws, key, harness=harness, account=account, repo=repo,
                    card=card, doing=doing), key)
            except ValueError as e:
                print(e if isinstance(e, session_routes.ConcludedClaim) else f"{e}: declare the work first, or give doing", file=sys.stderr)
                return 1
            if answer is False:
                return 1
            print(answer)
            return 1 if answer.startswith("REJECTED") else 0
        body = {"state": "announce"}
        if harness:
            body["harness"], body["account"] = harness, account
        if m["card"]:
            body["card"] = m["card"]
        if not doing:
            card = said(lambda: session_routes.executing_card(session, token))
            if card is False:
                return 1   # the read's refusal is said; the no-card repair would be false here
            if card is None:
                print("announce carries no doing, and no live card of this session's names one to "
                      "take it from: declare the work first, or give doing", file=sys.stderr)
                return 1
            doing = card["name"]
        body["doing"] = doing
    elif verb in ("ask", "recommend"):
        return _need_on_go(verb, session, token, text, retry_id, said)
    elif verb == "wait":
        return _wait_on_go(ws, session, token, text, retry_id, said)
    else:
        body = status_body(verb, text)
        if body is None:
            print("malformed done: [--card <id>] <result>" if verb == "done" else "malformed blocked: on <what>", file=sys.stderr)
            return 1
    key = retry_id or occurrence()
    print(f"id {key}", file=sys.stderr)
    answer = said(lambda: session_routes.status(session, token, key, body), key)
    if answer is False:
        return 1
    if isinstance(answer, dict) and answer.get("status") == "waiting":
        # The session's own pipeline is in flight: the platform waits on it in the block's place.
        wait = f" (wait {answer['wait']})" if answer.get("wait") else ""
        print(f"not blocked: you wait on {answer.get('waiting') or 'your own pipeline'}{wait}, told on your stream "
              "when it lands; nothing was filed for the seat")
        return 0
    print(f"registered: {verb}" + (f" {text}" if text else ""))
    if verb == "done":
        _done_snapshot()
    return 0


def status_body(verb: str, text: str) -> dict | None:
    """The status route's body for a `done` (`[--card <id>] <result>`) or a `blocked`
    (`[--card <id>] on <what>`); None for a malformed one. A done names the card whose part it
    finished, and a blocked may bind its word to one (doc 203 D2); unnamed, Go takes the one card
    the session holds, and refuses when it holds more (doc 199 §3)."""
    if verb == "done":
        m = re.fullmatch(r"--card (?P<card>\S+)(?:\s+(?P<what>.*))?", text, re.S)
        if (text == "--card" or text.startswith("--card ")) and m is None:
            return None
        return {"state": "done", "what": (m["what"] or "").strip(), "card": m["card"]} if m else {"state": "done", "what": text}
    m = re.fullmatch(r"(?:--card (?P<card>\S+)\s+)?on (?:(?P<by>" + "|".join(BLOCKED_BY) + r"):?\s+)?(?P<what>.+)", text, re.S)
    if m is None:
        return None
    body = {"state": "blocked", "blocker": m["what"].strip()}
    if m["by"]:
        body["by"] = m["by"]
    if m["card"]:
        body["card"] = m["card"]
    return body


def _wait_on_go(ws: Path, session: str, token: str, text: str, retry_id: str | None, said) -> int:
    """A wait on Go's waits route: a pull request's merge or verdict in the checkout's repository,
    or a time, told once it holds."""
    import session_routes
    import verb_grammar
    cancelled = WAIT_CANCEL.fullmatch(text)
    if cancelled:
        key = retry_id or occurrence()
        print(f"id {key}", file=sys.stderr)
        answer = said(lambda: session_routes.cancel_wait(session, token, key, cancelled["id"]), key)
        if answer is False:
            return 1
        print(f"cancelled: wait {session} {answer['id']}, it was {answer['from']}")
        return 0
    card, text = wait_card(text)
    status = verb_grammar.parse_status(line("wait", session, text))
    body: dict = {"kind": status["kind"]}
    if card:
        body["card"] = card
    if status["kind"] == "at":
        body["at"] = status["on"]
    else:
        body.update(repo=session_routes.card_repo(session_routes.checkout(), "run it in the pull request's checkout", token),
                    pr=int(status["on"]))
    if "recheck" in status:
        body["recheck"] = status["recheck"]
    key = retry_id or occurrence()
    print(f"id {key}", file=sys.stderr)
    answer = said(lambda: session_routes.wait(session, token, key, body), key)
    if answer is False:
        return 1
    print(f"registered: wait {session} {answer['id']}")
    return 0


def _join_on_go(session: str, token: str, code: str, retry_id: str | None) -> int:
    """The code a waiting install printed, sent to the phones of the person behind this session. The
    install's own link always stands beside it, so what the reader is told ends there."""
    import refusal
    import session_routes
    link = "give your person the link the install printed"
    key = retry_id or occurrence()
    print(f"id {key}", file=sys.stderr)
    try:
        answer = session_routes.join(session, token, key, code)
    except session_routes.Refused as e:
        if (stale := session_routes.unrepairable(e, session)) is not None:
            print(display_reply(stale), file=sys.stderr)
        elif session_routes.settled(e):
            # The server's sentence says what is next for each reason; one without a sentence has the link.
            print(display_reply(f"{refusal.PREFIX}{e}" + ("" if refusal.titled(e) else f"; {link}")), file=sys.stderr)
        else:
            print(f"{refusal.PREFIX}{display_reply(str(e))}; send it again with --retry={key}, or {link}", file=sys.stderr)
        return 1
    except session_routes.Unsent as e:
        print(f"no answer ({display_reply(str(e))}), so it may have been asked; send it again with --retry={key}, or {link}", file=sys.stderr)
        return 1
    phones = answer["phones"]
    sent = f"sent to {phones} of your person's phones" if phones else "no notification was sent: your person opens the 2mw2lt app to see it"
    print(f"asked: {sent}; it stands until {answer['expires_at']}\n"
          f"tell them to check it there; the install carries on by itself once they approve. A code is asked once: if it lapses, {link}")
    return 0


def _need_on_go(verb: str, session: str, token: str, text: str, retry_id: str | None, said) -> int:
    """An ask or a recommendation raised on Go's needs route, about the card the session executes
    when it executes one. A structured ask's fields are the route's own."""
    import session_routes
    import verb_grammar
    body: dict = {"kind": verb, "question": text}
    if verb == "ask" and text.startswith("json {"):
        body = {"kind": verb, **verb_grammar.structured_ask(text)}
    card = said(lambda: session_routes.executing_card(session, token))
    if card is False:
        return 1
    if card is not None:
        body["card"] = card["id"]
    key = retry_id or occurrence()
    print(f"id {key}", file=sys.stderr)
    need = said(lambda: session_routes.raise_need(token, key, body), key)
    if need is False:
        return 1
    print(f"registered: {verb} {need['need']['id']}")
    return 0


def main(argv: list[str]) -> int:
    if help_requested("verb", argv):
        print(script_help("verb", topic=argv[0] if len(argv) == 2 else None))
        return 0
    if len(argv) < 3:
        return error("verb", "verb requires a board verb, session, and text")
    verb, session, rest = argv[0], argv[1], argv[2:]
    if verb not in VERBS:
        return error("verb", f"{verb!r} is not a board verb. To speak to a session or the brain, use say.py")
    if not ack.valid_token(session) or session.startswith("-"):
        return error("verb", "verb requires a session name")
    # One token, `--retry=<id>`, so nothing has to guess where the text stops. The two-word form
    # could not: a status line whose own last words are `--retry <id-shaped token>` is
    # indistinguishable from the flag, and silently truncating the text there would write the row
    # under an id the operator never chose.
    retry_id = None
    if rest and rest[-1].startswith("--retry"):
        flag = rest[-1]
        rest = rest[:-1]
        retry_id = flag.partition("=")[2]
        if not OCCURRENCE.fullmatch(retry_id):
            return error("verb", "--retry=<id> needs the id a previous send printed")
    text = (sys.stdin.read() if rest == ["-"] else " ".join(rest)).strip()
    if not text:
        return error("verb", f"nothing to say for {verb}")
    # The grammar is judged before anything is looked up: a malformed invocation crosses no
    # boundary. An announce with no doing, which the status grammar refuses, is Go's to admit.
    unparsed = False
    if verb == "join" and len(text.split()) != 1:
        return error("verb", "join takes the one code the install printed")
    if verb in ("announce", "blocked", "wait"):
        import verb_grammar
        # A wait or a blocked names its card the way one always has (doc 200 D8, doc 203 D2):
        # the prefix comes off before the line is judged, and a `--card` naming no card is
        # refused with it on.
        judged = wait_card(text)[1] if verb in ("wait", "blocked") else text
        unparsed = judged is None or verb_grammar.parse_status(line(verb, session, judged)) is None and not (
            verb == "wait" and WAIT_CANCEL.fullmatch(text))
        go_shape = verb == "announce" and ANNOUNCE.fullmatch(text) is not None
        if unparsed and not go_shape:
            return error("verb", f"malformed {verb}")
    if verb == "ask" and text.startswith("json {"):
        import verb_grammar
        if verb_grammar.structured_ask(text) is None:
            return error("verb", "malformed structured ask: name a non-empty question and valid options")
    try:
        ws = _workspace()
    except (subprocess.SubprocessError, OSError) as e:
        print(f"the workspace lookup failed ({e}); nothing was sent — send it again", file=sys.stderr)
        return 1
    if ws is None:
        print("not in a checkout: a board verb is sent on the session's stored token, which the "
              "checkout holds; nothing was sent", file=sys.stderr)
        return 1
    return _on_go(ws, verb, session, text, retry_id)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
