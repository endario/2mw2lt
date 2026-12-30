#!/usr/bin/env python3
"""The deciding hook: a Claude Code `PermissionRequest` command hook beside the observe hook
(#4823, design §6.1 and §8.2). The terminal draws its dialog while this waits, and whichever
answers first wins (spike B). It long-polls this machine's agent for the ask's decision:

  GET /steering/surface/ask?session=<the hook's session_id>&ask=<the call's tool_use_id>&input=<its digest>&hook=<this hook's id>

and the agent answers one of

  {"decision": "pending"}                                     poll again
  {"decision": "settled"}                                     answered elsewhere: decide nothing
  {"decision": "allow"}
  {"decision": "allow-exact", "command": "..."}               the seat's: Bash running exactly that
  {"decision": "deny", "message": "...", "interrupt": true}   interrupt is the terminal's "No"
  {"decision": "answer", "answers": {"<question>": "<answer>"}}   AskUserQuestion only

A session that holds the seat is denied first, in question_guard.py's words, and never polls: its turn
would read no frame while the dialog stood (#14963).

Anything else, an agent that does not answer and the wait running out included, exits 0 with no
output, which leaves the dialog to the person. Never exit 2 here: for this event it denies.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import python_floor  # noqa: E402
python_floor.hook(blocking=False)  # PermissionRequest: an exit 2 would deny the ask

import json
import os
import socket
import time
import urllib.parse
import uuid

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "enroll"))
import local_workspace  # noqa: E402
import pretool  # noqa: E402
import question_guard  # noqa: E402
import supervision  # noqa: E402
import verb_help  # noqa: E402
import urllib.error  # noqa: E402
from door import record, send  # noqa: E402
from local_workspace import workspace_root  # noqa: E402

# Under the settings timeout `hooks.DECIDE_TIMEOUT`, so the hook ends by itself rather than by
# the harness's kill: 3.6 measured the wait holding through 585 s under a 600 s timeout and an
# hour under 3600, the dialog answerable throughout (design §12). The margin covers the hook's
# own start and the poll in flight when the wait ends. Keep this 10 s under hooks.DECIDE_TIMEOUT;
# importing hooks here is an edge the client boundary keeps out.
WAIT = 3590.0
POLL = 60.0  # one request's bound: the agent holds a poll for less and answers `pending`
PACE = 1.0   # the least time between polls, so an agent that answers `pending` at once is not spun
REFUSED = 5.0  # telling the agent a decision it handed decides nothing is a local call


def chosen(tool_input: dict, choose: object) -> tuple[dict | None, str]:
    """The answers map for labels chosen among a question's drawn options, one per question in the
    order asked (doc 212), or None and why: the seat chooses among what the dialog offered and
    writes no text, so a label no option bears is refused here, where the question itself is."""
    questions = [q for q in tool_input.get("questions") or [] if isinstance(q, dict)]
    if not isinstance(choose, list) or any(not isinstance(c, str) for c in choose):
        return None, "choose is not a list of labels"
    if not questions or len(choose) != len(questions):
        return None, f"choose names {len(choose)} label(s) for the dialog's {len(questions)} question(s)"
    answers = {}
    for q, label in zip(questions, choose):
        offered = [o.get("label") for o in q.get("options") or [] if isinstance(o, dict)]
        if label not in offered:
            return None, f"{label[:80]!r} is not an option of the question {str(q.get('question'))[:80]!r}"
        answers[q.get("question")] = label
    return answers, ""


def allowed(hook: dict) -> dict:
    """The allow of the call as it stands. Claude Code checks a call again whose allow hands an input
    back, even its own: a removal it keeps for a person is then asked again, and the dialog stays up
    with this hook gone (#15427, measured in doc 212 §3.4). A plan's approval is the one that needs its
    input: a bare allow leaves its dialog up, in the terminal and in VS Code alike (#8260)."""
    if hook.get("tool_name") == "ExitPlanMode":
        return {"behavior": "allow", "updatedInput": hook["tool_input"]}
    return {"behavior": "allow"}


def decision(hook: dict, answer: object) -> tuple[dict | None, str]:
    """The hook output for the agent's answer, or None and the check it failed."""
    if not isinstance(answer, dict):
        return None, f"the answer is a JSON {type(answer).__name__}, not an object"
    kind = answer.get("decision")
    asking = hook.get("tool_name") == "AskUserQuestion"
    if kind == "allow":
        if asking:  # allowing a question with no answers would answer it empty
            return None, "an allow for AskUserQuestion carries no answers; it takes an answer decision"
        if not isinstance(hook.get("tool_input"), dict):
            return None, "the request carries no tool input for the allow to cover"
        out = allowed(hook)
        if answer.get("always") is True:
            # The desk's "Always allow": the suggestions this hook's own request carries, echoed
            # back as the dialog's option 2 writes it — a rule to the project's settings, never a
            # mode change or a session-scoped grant (unit 3.6's measurement).
            rules = supervision.always_rules(hook.get("permission_suggestions"))
            if rules:
                out["updatedPermissions"] = rules
            else:
                return ({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": out}},
                        "an always whose suggestions no longer carry the domain-rule shape; "
                        "allowed once, nothing written for later asks")
    elif kind == "allow-exact":
        # The seat's allow (doc 212 §3) is bound here, against the call's own input, which no
        # observation can stand in for: Bash running exactly the command the brain wrote out, beside
        # no argument that changes what it does.
        tool_input = hook.get("tool_input")
        command = answer.get("command")
        if hook.get("tool_name") != "Bash" or not isinstance(tool_input, dict):
            return None, f"an allow-exact for {str(hook.get('tool_name'))[:40]!r}, which is not a shell command"
        if not isinstance(command, str) or tool_input.get("command") != command:
            return None, "the call does not run exactly the command the seat allowed"
        if not set(tool_input) <= supervision.SEAT_INERT:
            return None, f"the call carries {sorted(set(tool_input) - supervision.SEAT_INERT)}, which the seat did not see"
        out = allowed(hook)
    elif kind == "deny":
        message = answer.get("message")
        out = {"behavior": "deny",
               "message": message if isinstance(message, str) and message else "Denied from the console."}
        if answer.get("interrupt") is True:
            out["interrupt"] = True
    elif kind == "answer":
        if not asking:
            return None, f"an answer decision for {hook.get('tool_name')!r}, which asks no question"
        tool_input = hook.get("tool_input") if isinstance(hook.get("tool_input"), dict) else {}
        asked = {q.get("question") for q in tool_input.get("questions") or [] if isinstance(q, dict)}
        if "choose" in answer:
            answers, why = chosen(tool_input, answer["choose"])
            if answers is None:
                return None, why
            return {"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                           "decision": {"behavior": "allow", "updatedInput": {**tool_input, "answers": answers}}}}, ""
        answers = answer.get("answers")
        if not isinstance(answers, dict):
            return None, "answers is not an object"
        if any(not isinstance(v, str) for v in answers.values()):
            return None, "an answer is not text"
        # Every question the dialog asks, and only those: the model reads exactly this map.
        if set(answers) != asked or not asked:
            return None, (f"answers name {len(set(answers) - asked)} question(s) the dialog does not ask "
                          f"and leave {len(asked - set(answers))} of its {len(asked)} unanswered")
        out = {"behavior": "allow", "updatedInput": {**tool_input, "answers": answers}}
    else:
        return None, f"decision {str(kind)[:40]!r} is none this hook knows"
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": out}}, ""


def refused(ws: Path, hook: dict, ask: str, why: str) -> bool:
    """Tell the agent the decision it handed decides nothing, so the ask opens again to a corrected
    answer this hook, polling on, is handed (doc 212). False when it could not be told: an agent
    that holds it handed still would refuse the retry `decided-already`, so the dialog stays the
    person's rather than stand on an answer nothing can take back."""
    try:
        req = local_workspace.agent_request(ws, "/steering/surface/refused",
                                            # bound: a loopback post inside a PermissionRequest hook with its own budget; a miss returns False and the dialog stays the person's
                                            {"session": hook["session_id"], "ask": ask, "why": why[:300]}, timeout=1.0)
    except Exception as e:
        record("decide", f"ask {ask}: the agent's port could not be read: {type(e).__name__}: {e}", ws)
        return False
    if req is None:
        record("decide", "no agent key for this workspace; the dialog is the person's", ws)
        return False
    try:
        with send(req, timeout=REFUSED) as r:
            r.read()
    except Exception as e:
        record("decide", f"ask {ask}: the agent did not take the refusal: {type(e).__name__}: {e}", ws)
        return False
    return True


def wait(ws: Path, hook: dict, ask: str, deadline: float) -> dict | None:
    """Poll the agent until it decides, says the ask settled, or cannot be reached. An answer the
    hook cannot apply is refused back to the agent and the poll goes on, so a corrected answer
    reaches the dialog while it stands."""
    # The hook's own id: the agent hands a decision again only to the hook it handed it to (#10840).
    query = urllib.parse.urlencode({"session": hook["session_id"], "ask": ask,
                                    "input": supervision.input_digest(hook), "hook": uuid.uuid4().hex})
    try:
        # bound: reading the agent's port inside a PermissionRequest hook; a miss ends the wait and the dialog stays the person's
        req = local_workspace.agent_request(ws, f"/steering/surface/ask?{query}", None, timeout=1.0)
    except Exception as e:
        record("decide", f"ask {ask}: the agent's port could not be read: {type(e).__name__}: {e}", ws)
        return None
    if req is None:
        record("decide", "no agent key for this workspace; the dialog is the person's", ws)
        return None
    while (left := deadline - time.monotonic()) > 0:
        polled = time.monotonic()
        try:
            with send(req, timeout=min(POLL, left)) as r:
                answer = json.loads(r.read() or b"{}")
        except socket.timeout:  # TimeoutError from 3.10; a poll held past its bound is asked again while the wait lasts
            continue
        except urllib.error.HTTPError as e:
            record("decide", f"ask {ask}: the agent refused the poll: {e.code} {e.read(200).decode(errors='replace')}", ws)
            return None
        except Exception as e:  # unreachable or unreadable: the dialog stays the person's
            record("decide", f"ask {ask}: the agent gave no decision: {type(e).__name__}: {e}", ws)
            return None
        if isinstance(answer, dict) and answer.get("decision") == "pending":
            time.sleep(max(0.0, min(PACE - (time.monotonic() - polled), deadline - time.monotonic())))
            continue
        if isinstance(answer, dict) and answer.get("decision") == "settled":
            return None
        out, why = decision(hook, answer)
        if out is None:
            record("decide", f"ask {ask}: the agent's answer decides nothing: {why}", ws)
            if not refused(ws, hook, ask, why):
                return None
            continue
        if why:
            record("decide", f"ask {ask}: {why}", ws)
        return out
    record("decide", f"ask {ask}: no decision within {WAIT:.0f}s; the dialog is the person's", ws)
    return None


def main() -> int:
    argv = sys.argv[1:]
    if verb_help.help_requested("decide", argv, bare=False):
        print(verb_help.script_help("decide")); return 0
    if argv:
        verb_help.error("decide", f"unexpected arguments: {' '.join(argv)}")
        return 0
    deadline = time.monotonic() + WAIT
    try:
        hook = json.load(sys.stdin)
    except ValueError as e:
        record("decide", f"the hook's input is not JSON: {e}")
        return 0
    if not isinstance(hook, dict) or hook.get("hook_event_name") != "PermissionRequest" \
            or not isinstance(hook.get("session_id"), str) or not hook["session_id"]:
        return 0
    anchor = Path(os.environ.get("CLAUDE_PROJECT_DIR") or hook.get("cwd") or os.getcwd())
    try:
        # bound: workspace lookup inside a PermissionRequest hook; a miss records it and the dialog stays the person's
        ws = workspace_root(anchor, timeout=2.0)
    except Exception as e:
        record("decide", f"no workspace at {anchor}: {type(e).__name__}: {e}", anchor)
        return 0
    # The seat is only ever denied here: where this cannot tell, the desk is asked as for any session.
    if why := question_guard.refusal(hook):
        sys.stdout.write(json.dumps(question_guard.denial(why)) + "\n"); sys.stdout.flush()
        return 0
    # The request carries no tool id (#7837); the observe hook's record of the thread's PreToolUse
    # names the call, and an ask it cannot name is not polled for.
    pretool.stamp_tool(ws, hook)
    ask = hook.get("tool_use_id")
    if not isinstance(ask, str) or not ask:
        record("decide", "a permission request no PreToolUse named; the dialog is the person's", ws)
        return 0
    out = wait(ws, hook, ask, deadline)
    if out is not None:
        sys.stdout.write(json.dumps(out) + "\n"); sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
