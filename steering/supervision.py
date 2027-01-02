"""Supervision (doc 15 §6): what a harness's hook payload may put in an observation."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

ADMITTED = {"Notification", "PermissionRequest", "PermissionDenied", "PreToolUse", "PostToolUse",
            "PostToolUseFailure", "Elicitation", "ElicitationResult", "Stop", "StopFailure", "UserPromptSubmit",
            "PreCompact"}  # doc 154 §8: a compaction, recorded against the session's checkpoint
TRIGGERS = {"manual", "auto"}  # what `PreCompact` says started it
HEAD_BYTES = 480
# The most of a shell command a permission dialog's observation carries (#13855): the seat allows one only
# by writing it out whole (doc 212 §3), so it has more room than an excerpt. The door keeps a dialog's words
# in 4000 characters, and this leaves the rest of them theirs.
ASK_BYTES = 3500
# A Bash call's arguments besides its command that leave what it runs unchanged: the seat's allow judges
# the command alone (doc 212 §3), so a call carrying any other is not one the seat can allow.
SEAT_INERT = frozenset({"command", "description", "timeout"})
# The one tool whose call the seat may allow (decide.py), and so the one whose ask has ASK_BYTES' room.
SHELL_TOOL = "Bash"
_KEEP = ("prompt_id", "tool_use_id", "elicitation_id", "agent_id", "notification_type", "tool_name")
# Claude's documented StopFailure error types; anything else is text and is not kept.
ERROR_CLASSES = {"rate_limit", "overloaded", "authentication_failed", "oauth_org_not_allowed", "account_on_hold",
                 "billing_error", "invalid_request", "model_not_found", "server_error", "max_output_tokens", "unknown"}
NOTIFICATION_TYPES = {"permission_prompt", "idle_prompt", "auth_success", "elicitation_dialog", "elicitation_url_dialog",
                      "elicitation_complete", "elicitation_response", "agent_needs_input", "agent_completed",
                      "quota_auto_resume_fired", "quota_auto_resume_stale", "quota_auto_resume_disabled"}


MIN_VERSION = (2, 1, 196)  # prompt_id on every hook (doc 15 §3)
_REGISTRY = json.loads(
    (Path(__file__).resolve().parent / "harness_identity.json").read_text())["harnesses"]
# The harnesses whose hook payloads this adapter admits — the registry's self-observed ones —
# each with its own version floor. The floor is Claude Code's fact; another self-observed
# runtime sends Claude-shaped payloads on its own version line, which Claude's floor does not
# measure (#6257), so it has none.
FLOORS: dict[str, tuple[int, ...]] = {
    e["name"]: MIN_VERSION if e["name"] == "claude" else ()
    for e in _REGISTRY if "self-observed" in e.get("can", ())}
# What a permission dialog is about, in the order a tool names it. The owner is being asked to
# allow one act, and this is the argument that says which (#812).
ASK_KEYS = ("command", "file_path", "path", "url", "pattern")
ASK_OPTIONS = 8  # labels kept from one question; the tool offers four and an "Other"


def input_digest(hook: dict) -> str:
    """A call's tool and input as the call record, the ask and the deciding hook's poll name it."""
    call = {"tool": hook.get("tool_name"), "input": hook.get("tool_input")}
    return hashlib.sha256(json.dumps(call, sort_keys=True).encode()).hexdigest()


def always_rules(suggestions: object) -> list:
    """The `permission_suggestions` entries a deciding hook may echo back as `updatedPermissions`
    for the dialog's own "don't ask again" (#4823 unit 3.6): every entry an `addRules` of behavior
    `allow` to `localSettings` whose rules are domain-scoped. Measured on Claude Code 2.1.299: echoing that
    shape writes the rule the dialog's option 2 writes, and nothing else does — a `setMode`
    entry switches the session's mode, an `addDirectories` entry grants session-scoped access
    where option 2 grants the project's, and an exact-command rule (a bare `ruleContent`) is
    narrower than the prefix option 2 offers. Any entry outside the shape offers nothing, so one
    list is either all echoable or not offered at all.
    """
    if not isinstance(suggestions, list) or not suggestions:
        return []
    out = []
    for s in suggestions:
        if not isinstance(s, dict) or s.get("type") != "addRules" or s.get("destination") != "localSettings" or s.get("behavior") != "allow":
            return []
        rules = s.get("rules")
        if not isinstance(rules, list) or not rules:
            return []
        for r in rules:
            content = r.get("ruleContent") if isinstance(r, dict) else None
            if not isinstance(content, str) or not content.startswith("domain:"):
                return []
        out.append(s)
    return out


def _version(v: str) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in v.split(".")[:3])
    except ValueError:
        return ()


def _cut(text: object, bound: int = HEAD_BYTES) -> bool:
    """Whether `head` leaves any of this behind: text longer than bound, or text it cannot encode."""
    if not isinstance(text, str):
        return False
    try:
        return len(text.encode()) > bound
    except UnicodeEncodeError:
        return True


def head(text: object, bound: int = HEAD_BYTES) -> str | None:
    """text whole when it fits bound, else None: withheld, never cut (#12513). The rules that scan
    it downstream match a credential whole, and a cut can end inside one, leaving its first characters
    past every rule. Text that cannot be encoded is withheld too, and the observation still stands."""
    if not isinstance(text, str) or not text or _cut(text, bound):
        return None
    return text


def unscanned(o: dict, tool_input: object = None) -> dict:
    """o as it may be spooled or sent where nothing is known to scan it: an ask past HEAD_BYTES gives way to
    the call's own description, as one past its bound does, so the room a dialog's command has (ASK_BYTES) is
    only ever a scanned one's."""
    if not _cut(o.get("ask_head")):
        return o
    said = head(tool_input.get("description")) if isinstance(tool_input, dict) else None
    return {**{k: v for k, v in o.items() if k != "ask_head"}, **({"ask_head": said} if said else {}), "ask_truncated": True}


def _shell_ask(command: str, tool_input: dict) -> dict:
    """A dialog's shell command (#13855): whole up to ASK_BYTES, with its length, which tells the door a
    copy an older agent cut from the command itself. Past the bound the ask is the
    command's own description, under `truncated`: an agent scans the fields it knows, so the description
    travels in one of them rather than in a field of its own that an older agent would relay unscanned.
    `beside` says the call sets more than SEAT_INERT, never what: an argument's name is text too."""
    whole = head(command, ASK_BYTES)
    out = {"ask": whole} if whole else {"ask": head(tool_input.get("description")), "truncated": True}
    if not set(tool_input) <= SEAT_INERT:
        out["beside"] = True
    try:
        out["bytes"] = len(command.encode())
    except UnicodeEncodeError:
        pass
    return out


def ask(tool_name: object, tool_input: object, dialog: bool = False) -> dict | None:
    """What a person is being asked, from the tool input the hook delivered (#812).

    `{ask, options?, truncated?}`, kept apart rather than composed into a line: a console
    drawing this in a narrow column elides the command and keeps the tool, and a question's
    options are a list there and a count elsewhere — neither is recoverable from prose.
    A `dialog`'s shell command is `_shell_ask`'s.
    """
    if not isinstance(tool_input, dict):
        return None
    if tool_name == "AskUserQuestion":
        questions = tool_input.get("questions")
        q = questions[0] if isinstance(questions, list) and questions and isinstance(questions[0], dict) else {}
        text = q.get("question")
        options = q.get("options") if isinstance(q.get("options"), list) else []
        named = [o["label"] for o in options
                 if isinstance(o, dict) and isinstance(o.get("label"), str) and o["label"]]
        labels = [head(label) or "" for label in named[:ASK_OPTIONS]]
        out = {"ask": head(text)} if isinstance(text, str) and text else {}
        if labels:
            out["options"] = labels
        if out and (_cut(text) or len(labels) < len(named) or any(_cut(label) for label in named)
                    or len(questions if isinstance(questions, list) else []) > 1):
            out["truncated"] = True
        return out or None
    for k in ASK_KEYS:
        v = tool_input.get(k)
        if isinstance(v, str) and v:
            if dialog and tool_name == SHELL_TOOL and k == "command":
                return _shell_ask(v, tool_input)
            return {"ask": head(v), **({"truncated": True} if _cut(v) else {})}
    return None


def observe(hook: dict, occurrence: str, observed_at: str, source_version: str, epoch: int,
            source: str = "claude") -> dict | None:
    """The allow-listed observation from one Claude hook payload — identifiers and enums only.
    None for an event this slice does not consume, a payload without its session, or a
    Claude Code below the version floor (coverage `none`, not a guess), or a source this adapter
    does not admit."""
    event = hook.get("hook_event_name")
    sid = hook.get("session_id")
    floor = FLOORS.get(source)
    if (floor is None or event not in ADMITTED or not isinstance(sid, str) or not sid
            or not source_version or _version(source_version) < floor):
        return None
    o = {"v": 4, "source": source, "source_version": source_version, "session": sid, "epoch": epoch,
         "event": event, "occurrence": occurrence, "observed_at": observed_at}
    for k in _KEEP:
        v = hook.get(k)
        if isinstance(v, str) and v:
            if k == "notification_type":
                o[k] = v if v in NOTIFICATION_TYPES else "unknown"
            elif k == "tool_name":
                # AskUserQuestion is the name the reducer distinguishes; a permission's tool is
                # what the owner is being asked to allow (#812), and a denial's what was refused
                # (#7039). A tool call's own is the step the desk says runs now: without it the
                # daemon reads every tool as the model thinking (63f10771). Its arguments stay out.
                if event in ("PreToolUse", "PermissionRequest", "PermissionDenied"):
                    o[k] = v
            else:
                o[k] = v
    if event == "PreCompact":
        # v6: a daemon older than the event answers `future version`, and the sender parks it
        # until that daemon is replaced, rather than refusing it for good.
        o["v"] = 6
        if hook.get("trigger") in TRIGGERS:
            o["trigger"] = hook["trigger"]  # never `custom_instructions`, which is a person's words
    if event == "StopFailure":
        e = hook.get("error")
        o["error_class"] = e if e in ERROR_CLASSES else "unknown"
    if event == "UserPromptSubmit":
        h = head(hook.get("prompt"))
        if h:
            o["prompt_head"] = h
    # The two events that open a dialog somebody has to answer. Every other `PreToolUse` is an
    # ordinary tool call, and keeping its arguments would put every command this session runs
    # in the store for good.
    if event == "PermissionDenied":
        # What was refused and why, so a turn that ends on the refusal can say so (#7039).
        r = head(hook.get("reason"))
        if r:
            o["denied_reason"] = r
    if event in ("PermissionRequest", "PermissionDenied") or (event == "PreToolUse" and hook.get("tool_name") == "AskUserQuestion"):
        a = ask(hook.get("tool_name"), hook.get("tool_input"), event == "PermissionRequest")
        if a:
            # The version is the floor this record needs, not the adapter's own: a rollout
            # parks what a sink cannot read, and an observation carrying no ask is still v4.
            o["v"] = 5
            for field, k in (("ask_head", "ask"), ("ask_options", "options"), ("ask_truncated", "truncated"),
                             ("ask_bytes", "bytes"), ("ask_beside", "beside")):
                if a.get(k):
                    o[field] = a[k]
    # An ask whose "always allow" the desk may offer: the suggestions' shape is the one a deciding
    # hook can echo as the dialog's own option 2 (#4823 unit 3.6). Added beside the ask fields, not
    # within them, so a sink that knows it not still reads the ask.
    if event == "PermissionRequest" or event == "PreToolUse" and hook.get("tool_name") == "AskUserQuestion":
        # The digest of the call's input, which the agent holds the ask to: a deciding hook that
        # names another call is never handed its decision (#10840). A digest, never the input.
        o["ask_input"] = input_digest(hook)
    if event == "PermissionRequest" and hook.get("permission_mode") == "bypassPermissions":
        # The session's own word, which earns it only a deny (doc 212 §3.2), never an allow (§7).
        o["ask_bypassed"] = True
    if event == "PermissionRequest" and always_rules(hook.get("permission_suggestions")):
        o["ask_always"] = True
    return o
