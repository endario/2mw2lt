#!/usr/bin/env python3
"""`connect.py [--as <account>] [--doing <text>] [<session>]`: this session, talking to steering.

Run it at the start of a session and after every restart of its process. The account is derived
from the config directory the harness is running under, so `--as` is an override rather than
something to supply.

A harness that does not tell its own process which session it is takes `--provider` and
`--provider-session`, and `--pid` for the process to derive a runtime identity from. What
differs between harnesses is asked of `harness`.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
import os
import re
import shlex
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from local_workspace import (KEY_HEADER, LOCAL_READ_SECONDS, LocalReadTimeout, agent_auth, agent_port,  # noqa: E402
                             hooks_root, local_read, origin_slug, required_workspace_root, workspace_header)
from ack import provider_ids, remove, token_path, valid_token  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from bind import Refused, Unclaimed, bind, incarnation, incarnation_of, pid_arg, records  # noqa: E402
import machine_harness as harness_mod  # noqa: E402
from process_probe import Undetermined  # noqa: E402
import hooks  # noqa: E402
import bearer_file  # noqa: E402
import python_floor  # noqa: E402
import checkout_binding  # noqa: E402
import holder  # noqa: E402
from holder import note as holder_note  # noqa: E402
from verb_help import current_args, error, help_requested, script_help  # noqa: E402

# What this module's import does not pay for (#9342): `door` (with urllib, ssl and http.client
# behind it), `account_of` and `witness` ride only the paths that use them, imported at the
# point of use. `door` and `account_of` are reached from outside as `connect.<name>` too, so
# this seam hands the same module object to that reach as the point-of-use imports see — which
# preserves mutating the shared module's attributes (`connect.door.get = …`), not rebinding
# `connect.door` itself: the point-of-use `import door` would still see the real module.
def __getattr__(name: str):
    if name == "door":
        import door  # noqa: E402
        value = globals()["door"] = door
        return value
    if name == "account_of":
        from transcript_proof import account_of  # noqa: E402
        value = globals()["account_of"] = account_of
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

STALE = ("unknown, detached or stale token", "is not enrolled")

# The onboarding every entry route prints (#9153): the standing rules of this workspace's work,
# the same block every launch's brief carries, so no brief repeats them. Held one text with the
# platform's copy by steering's onboarding guard.
STANDING_RULES = """standing rules — every session, however started, works this way:
- claim your branch once, which announces it: taking.py <session> branch, or, when you execute no card, verb.py announce <session> as <account> on <branch> doing "<work>"
- open the work's pull request as a draft and keep it draft through every gate round
- mark it ready only after the reviewer's ship it
- where a workspace's standing bulletin line from the seat says how checks or merging are done, it overrides these steps
- run only the tests your change touches, by name (go test -run 'TestA|TestB' ./pkg/, one test file, one guard), never a whole package, a shard or the suite where you sit; once per passed head, after ship it and never per round, dispatch with ci.py run --shards … --chunks … the named parts that hold the guards your changed paths read, and have that run pass before the pull request is marked ready or merged, keeping on with the work while it runs (a change no guard reads owes none; if the pool cannot take it now, say so and merge on your spot-runs; where the repository has no pool, its CI is its own workflows, and ci.py run --workflow <file> starts one that takes a dispatch; a guard that no workflow runs is run as the repository's instructions say, and one your machine cannot run is asked of the seat with verb.py blocked <session> on access "<the guards and the command that runs them>")
- never deploy and never query production
- synthetic load (CPU hogs to reproduce a load-failing test) is made only by load.py run --cpus <n> --seconds <s> -- <command>: bounded, its pids recorded, killed by pid and verified gone when the command ends; never hogs of your own started in the background, and never killed by pattern
- remove files with a plain rm that names each path literally: never inside a bash -c or sh -c script, and never the working directory or one above it
- push the repository direct when the plugin's public mirror refuses
- say done with the result and where to see it: verb.py done <session> "<result>\""""

# The knowledge index's own ceiling and tail, as the launch tail's block takes them
# (coordination's knowledge.BlockMax and its link line).
KNOWLEDGE_BLOCK_MAX = 3072
KNOWLEDGE_TAIL = "full brief: rest.py '/knowledge/brief'"


def project_dir() -> Path:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())


@dataclass
class Options:
    """What both commands take. `rotate.py` shares this: it enrols too, and one that could
    only name Claude's environment would put a Codex session's disclosed token beyond
    replacing."""
    named: str = ""                             # `--as`, an account or `<harness>/<account>`
    doing: str = ""
    session: str | None = None
    provider: str | None = None                 # `--provider`, or whichever says this is its own
    psession: str | None = None
    pid: int | None = None


def options(argv: list[str]) -> Options:
    """Raises `Refused` on anything the grammar does not hold, for the caller to print usage."""
    o, args = Options(), list(argv)
    while args and args[0].startswith("-"):
        flag = args.pop(0)
        if flag not in ("--as", "--doing", "--provider", "--provider-session", "--pid"):
            raise Refused(f"no such flag: {flag}")
        if not args or (flag != "--doing" and args[0].startswith("-")):
            raise Refused(f"{flag} takes a value")
        value = args.pop(0)
        if flag == "--as":
            o.named = value
        elif flag == "--doing":
            o.doing = value
        elif flag == "--provider":
            o.provider = value
        elif flag == "--provider-session":
            o.psession = value
        elif flag == "--pid":
            o.pid = pid_arg(value)
    if args:
        o.session = args.pop(0)
    if args:
        raise Refused("one session name at most")
    return o


def account(o: Options, h: harness_mod.Harness) -> str:
    """Derived, not asked for: the configuration directory in use is which account this is, and
    it is the same value the brain derives for a local session (#139). `--as` and
    `STEERING_ACCOUNT` stay as overrides for a harness that keeps no account in a directory."""
    from transcript_proof import account_of
    a = o.named or os.environ.get("STEERING_ACCOUNT", "").strip() \
        or account_of(h.config_dir(), h.provider)
    return f"{h.agent}/{a}" if a and "/" not in a else a


def harness_of(provider: str | None) -> harness_mod.Harness:
    """The harness named, or the one that says this process is one of its sessions."""
    if provider is None:
        try:
            return harness_mod.identify()
        except harness_mod.Unclaimed as why:
            raise Unclaimed(f"{why}: pass --provider <harness> --provider-session <id>") from None
        except harness_mod.NotIdentified as why:
            if why.reason:
                _record_unidentified(why.reason)
            raise Refused(f"{why}: name the one you mean with --provider") from None
    h = harness_mod.of(provider)
    if h is None:
        raise Refused(f"{provider} is not a provider: one of {', '.join(harness_mod.PROVIDERS)}")
    return h


def name_for(psession: str, taken: dict[str, dict] | None = None,
             project: Path | None = None) -> str:
    """A fresh workspace name; the enrolment record holds its full provider session.

    UUIDv7's clock prefix can collide (#895), so a colliding suffix grows.
    """
    payload = re.search(r"(?:[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|[0-9a-fA-F]{32,})\Z", psession)
    flat = (payload[0] if payload else psession).replace("-", "")
    base = (project or project_dir()).name
    occupied = {name.lower() for name, rec in (taken or {}).items()
                if rec.get("provider_session") and rec["provider_session"] != psession}
    for n in range(8, len(flat), 4):
        name = f"{base}-{flat[:n]}"
        if name.lower() not in occupied:
            return name
    return f"{base}-{flat}"


def speaks_for(rec: dict, psession: str) -> bool:
    """Whether this stored record is the one `psession` acts as: the session it was minted for, or
    for a Codex worker the thread its own processes name (`CODEX_THREAD_ID`)."""
    return bool(psession) and psession in (rec.get("provider_session"), rec.get("thread"))


def minted_name(taken: dict[str, dict], psession: str) -> str | None:
    """The name this workspace already holds a record for this provider session under.

    Asked before the name is derived, because a derived name is only stable while the sessions
    it was derived against stay enrolled: the session that had to grow its name would otherwise
    shrink back to the base once the collider detached, and enrol again under a second name
    while its own enrolment still stood. Two records minted for one session — a detached name's
    can outlive it beside the one its next connect wrote — are not this pick's to tell apart:
    `reconciled` asks the enrolment itself (#5661), and this order stands only where Go was not
    asked or said nothing.
    """
    for name, rec in taken.items():
        if speaks_for(rec, psession):
            return name
    return None


def reconciled(ws: Path, psession: str, pid: int | None,
               h: harness_mod.Harness) -> tuple[str, str, str, str] | None:
    """Connect's answer — (session, Go's answer to the bind, the runtime id, the provider
    session) — for the enrolment this provider session currently is, where more than one record
    here is minted for it (#5661). Go excludes two live names, so the record whose binding it
    admits is the current one and every other minted for the session is a retained name whose
    epoch is gone: its token is dropped, and the lookups that name no session — the hold's name,
    a say's speaker — are no longer ambiguous. None where no binding was admitted, dropping
    nothing (nothing here is current, or Go could not be asked): the caller proceeds as it did.
    """
    mine = [(name, rec) for name, rec in records(ws).items() if rec.get("provider_session") == psession]
    if len(mine) < 2:
        return None
    for name, rec in mine:
        answer, rid = bind(name, rec.get("token"), psession, pid, h.provider, ws)
        if answer.startswith("bound:"):
            for other, held in ((n, r) for n, r in mine if n != name):
                try:
                    remove(ws, other, held.get("token"))
                except OSError as why:
                    print(f"connect: the retained record of {other} at {token_path(ws, other)} was not removed: "
                          f"{why.strerror}", file=sys.stderr)
            return name, answer, rid, psession
        if not any(why in answer for why in STALE):
            return None
    return None


def own_enrolment(ws: Path, psession: str, session: str | None = None) -> tuple[str, str]:
    """(name, token) of the enrolment this provider session acts as: the one minted for it, or the
    name given, which is refused when the workspace minted it for another session. Every session
    in a workspace can read every stored token, so the name is the only thing standing between a
    typo and speaking with somebody else's credential (#1077)."""
    known = records(ws)
    name = session or minted_name(known, psession)
    if name is None:
        if len(known) == 1:
            name = next(iter(known))
        else:
            raise Refused("no enrollment is minted for this session in " + str(ws)
                          + (f"; it holds tokens for {', '.join(sorted(known))}" if known else "")
                          + ": run /2mw2lt:connect first")
    minted_for = (known.get(name) or {}).get("provider_session")
    if minted_for and not speaks_for(known[name], psession):
        raise Refused(f"{name} is another session's enrollment ({minted_for}): pass a name of your own")
    if session and name in known and not minted_for and len(known) > 1:
        # Stored by hand, with nothing saying whose it is, beside records that are somebody's.
        raise Refused(f"{name} was stored without the session it belongs to, so nothing shows it is "
                      f"yours: store it again with ack.py --store {name} --provider-session <id>, the token on stdin")
    token = (known.get(name) or {}).get("token")
    if not valid_token(token):
        raise Refused(f"no stored token for {name}: enroll first")
    return name, token


SPEAKER_FLAGS = ("--provider", "--provider-session")


def say_invocation(h: harness_mod.Harness, psession: str, session: str) -> str:
    """The one `say.py` this machine and this harness can actually run, ready to paste: to the
    brain (#3381); `--to <session>` reaches a peer instead.

    The provider pair is named unconditionally rather than only where the harness
    is silent: `speaking_as` accepts the pair that agrees with the process it runs in, and
    leaving it out is refused outright wherever two harnesses claim the session, which is the
    ordinary case on a machine running both. Printed whole and absolute, and the path quoted
    because an install under a directory with a space in it would otherwise run something else,
    because an invocation that has to be repaired before it runs is worth less than none.
    """
    return (f'"${{STEERING_PYTHON:-python3}}" {shlex.quote(str(HERE / "say.py"))} '
            f'--provider {h.provider} --provider-session {psession} {session} "<text>"')


def speaker_flags(argv: list[str], also: tuple[str, ...] = (), switches: tuple[str, ...] = ()) -> tuple[dict[str, str], list[str]] | None:
    """Leading speaker flags and switches, and what follows; None for malformed flags."""
    args, flags = list(argv), {}
    while args and args[0].startswith("-"):
        flag = args.pop(0)
        if flag in switches:
            if flag in flags:
                return None
            flags[flag] = "true"
            continue
        if flag not in SPEAKER_FLAGS + also or flag in flags or not args:
            return None
        value = args.pop(0)
        if not value.strip() or value.startswith("-"):
            return None
        if flag == "--provider" and value not in harness_mod.PROVIDERS:
            return None
        flags[flag] = value
    return flags, args


def speaking_as(ws: Path, session: str | None, flags: dict[str, str]) -> tuple[str, str]:
    """(name, token) a script sends as: `own_enrolment` for the provider session this process
    runs in, or the one the flags name where no harness identifies the process (#1105)."""
    return own_enrolment(ws, provider_session(flags), session)


def _record_unidentified(reason: str) -> None:
    """Why this process was not one harness's session, on stderr and, where the workspace can be
    found, in its hook log: `NotIdentified.reason`, never the refusal's own text, which may carry a
    value read from the environment. Finding the workspace is best-effort: no failure of it stands in
    for the refusal being explained."""
    import door
    try:
        ws = required_workspace_root(project_dir())
    except (SystemExit, Exception):
        ws = None
    door.record("speaker-unidentified", reason, ws)


def provider_session(flags: dict[str, str]) -> str:
    """The provider session this process runs in, or the one the flags name where no harness
    identifies the process. A harness that does say is not overruled by the flag, and a named
    provider that is silent while another harness identifies this process does not stand in for it.
    A launch's linked job and thread are two names for that same session."""
    provider = flags.get("--provider")
    named = flags.get("--provider-session")
    if why := harness_mod.zcode_binding_refusal():
        # The binding may be the one that says which session this is, so no flag or other
        # harness's claim stands over it.
        _record_unidentified("this zcode session names no session: "
                             + (harness_mod.zcode_unbound_reason or "its binding could not be read"))
        raise Refused(f"this zcode session names no session: {why}")
    try:
        own = harness_of(provider).whoami()[0]
    except Unclaimed:
        if not named:
            raise
        own = None  # no harness claims this process, so the session it names stands
    if named and own and named != own:
        import door
        mismatch = f"this harness is session {own}, not {named}: a session speaks only as itself"
        try:
            ws = required_workspace_root(project_dir())
        except SystemExit as why:
            door.record("speaker-alias-workspace-unavailable", f"{mismatch}; {why}")
            raise Refused(mismatch) from None
        try:
            known = records(ws)
            linked = provider_ids(known, named) == provider_ids(known, own)
        except ValueError as why:
            door.record("speaker-alias-ambiguous", str(why), ws)
            raise Refused(str(why)) from None
        if not linked:
            door.record("speaker-session-mismatch", mismatch, ws)
            raise Refused(mismatch)
    if named and not own:
        # A silent named provider is not this process's silence to claim: which harness runs it
        # is a fact of the process, not a flag.
        found = harness_mod.here()
        if len(found) > 1:
            said = harness_mod.contention(found)
            _record_unidentified(said)
            raise Refused(f"{said}: a session speaks only as itself")
        if found:
            raise Refused("this process is a session of " + found[0].provider
                          + ", which names its sessions itself: a session speaks only as itself")
    psession = own or named
    if not psession:
        raise Refused("this harness does not say which session this is: pass "
                      "--provider <harness> --provider-session <id>")
    return psession


def branch(project: Path | None = None) -> str:
    where = str(project or project_dir())
    try:
        out = local_read(["git", "-C", where, "branch", "--show-current"],
                         f"git branch --show-current in {where}", capture_output=True, text=True).stdout.strip()
    except LocalReadTimeout as e:
        # A busy machine's miss is not a checkout on no branch: the verb that asked refuses in the read's words.
        raise SystemExit(str(e)) from None
    except OSError:
        return ""
    return out


def head(project: Path | None = None) -> str:
    """The commit this checkout is on, or "" — what a gate asserts it means to have reviewed.

    GitHub can answer an older `headRefOid` for a moment after a push, and the branch name alone
    does not say which commit the asking session has (#1552).
    """
    where = str(project or project_dir())
    try:
        out = local_read(["git", "-C", where, "rev-parse", "HEAD"], f"git rev-parse HEAD in {where}",
                         capture_output=True, text=True)
    except LocalReadTimeout as e:
        # A busy machine's miss is not a checkout with no commit: the verb that asked refuses in the read's words.
        raise SystemExit(str(e)) from None
    except OSError:
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def enrol(ws: Path, session: str, account: str, doing: str, psession: str,
          h: harness_mod.Harness, project: Path | None = None, rid: str | None = None,
          seen=...) -> str:
    import door  # noqa: E402
    import session_routes  # noqa: E402
    # Go takes the name and the incarnation; account, branch and work are not enrolment's
    # (go-c5-session-client-design.md, "What C5 does not build").
    rid = rid or incarnation(psession, None, h.provider)[1]
    try:
        # `seen` is the stored token this enrolment was decided on (session_routes.enrol); unset, it is read there.
        return session_routes.enrol(ws, session, h.provider, psession, rid,
                                    *(() if seen is ... else (seen,)))["credential"]
    except session_routes.Refused as e:
        door.record("connect-enrol-refused", str(e), ws)
        raise Refused(session_routes.reconnect(e, session=session)) from None
    except session_routes.Unsent as e:
        door.record("connect-enrol-unsent", str(e), ws)
        raise Refused(f"{e}\nthe enrolment is kept, and the next connect sends it again") from None


def connect_incarnation(ws: Path, psession: str | None, pid: int | None,
                        provider: str) -> tuple[str, str]:
    """Derive the connecting process, retaining the check that refused the derivation."""
    import door  # noqa: E402
    try:
        return incarnation(psession, pid, provider)
    except Refused as why:
        door.record("connect-" + why.check, str(why), ws)
        raise
    except Undetermined as why:
        door.record("connect-incarnation-undetermined", str(why), ws)
        raise


def turn_held(ws: Path) -> tuple[str, str, str, str]:
    """Connect's answer inside a managed Codex worker's turn (#10265): its agent enrolled the worker,
    and holds the turn's bearer to that session, its thread and the runtime of the child it started.
    The cage holds no machine credential to witness or bind with, and a Linux cage's pids are not the
    agent's, so nothing is derived or sent here: the agent says what it holds."""
    import door  # noqa: E402
    import local_workspace  # noqa: E402
    try:
        held = local_workspace.launch_process()
    except OSError as why:
        door.record("connect-turn-unheld", str(why), ws)
        raise Refused(f"this Codex turn's agent does not hold it: {why}") from None
    session, psession = held.get("session"), held.get("psession")
    if not isinstance(session, str) or not session or not isinstance(psession, str) or not psession:
        why = "this Codex turn's agent holds no enrolment for it: its worker is relaunched, not reconnected"
        door.record("connect-turn-unenrolled", why, ws)
        raise Refused(why)
    return session, f"bound: {session}, held by its agent for this turn", held["runtime"], psession


def rehome_env(environ=os.environ) -> tuple[str, str] | None:
    """(name, provider session) a rehome's target is started with: the name the session being moved
    keeps, and the provider session it ran as. Neither set is no rehome; one alone is refused."""
    name, source = environ.get("STEERING_REHOME_AS", "").strip(), environ.get("STEERING_REHOME_FROM", "").strip()
    if name and source:
        return name, source
    if name or source:
        raise Refused("a rehome names the session it keeps (STEERING_REHOME_AS) and the provider session it "
                      "ran as (STEERING_REHOME_FROM), and only one of them is set")
    return None


def connect(ws: Path, session: str | None, account: str, doing: str,
            h: harness_mod.Harness, psession: str | None = None,
            pid: int | None = None, project: Path | None = None,
            rehome: tuple[str, str] | None = None) -> tuple[str, str, str, str]:
    """(session, Go's answer to the bind, the runtime id it named, the provider session).

    `project` is the directory the session is working in — the base its name is derived from. It is
    an argument rather than the ambient one because the agent enrolling a worker of its own
    holds its workspace explicitly and must not rest on where launchd started it.
    """
    import door  # noqa: E402
    if h.provider == "codex" and door.launch_bearer():
        return turn_held(ws)
    project = project or project_dir()
    known = records(ws)
    if not h.hooks:
        # The daemon binds the identity the launch enrolled (its job); the descriptor belongs
        # to the linked thread. Resolve before deriving a runtime, including with no exported id.
        try:
            enrolled, served = provider_ids(known, psession or h.whoami()[0])
        except ValueError as why:
            door.record("connect-alias-ambiguous", str(why), ws)
            raise Refused(str(why)) from None
        psession, rid = connect_incarnation(ws, served, pid, h.provider)
        if enrolled and enrolled != served:
            pid = pid or (h.harness_pid(served) if h.harness_pid else None)
            psession = enrolled
    else:
        psession, rid = connect_incarnation(ws, psession, pid, h.provider)
    if not h.hooks:
        # A harness that installs no hook posts no observation, and `bind:` is admitted only
        # for an incarnation the store has seen. This is what stands in (doc 47 §12); it is
        # refused rather than skipped, because a bind that follows would be refused anyway and
        # would say the wrong thing about why.
        import witness as witness_mod  # noqa: E402
        try:
            witness_mod.witness(ws, h, psession, rid)
        except witness_mod.Unwitnessed as why:
            raise Refused(f"{h.provider} could not be observed here: {why}")
        except OSError as why:
            door.record("connect-observation-io", str(why), ws)
            raise Refused(f"the observation for {psession} could not be sent: {why}")
    import session_routes  # noqa: E402
    if rehome:
        # A rehome's target connects under the name of the session it moves (#10867). That name's record
        # is still the source's, and its standing token binds the incarnation of the harness the session
        # left, so the target enrols instead.
        session, source = rehome
        held, held_token = (known.get(session) or {}).get("provider_session"), (known.get(session) or {}).get("token")
        if held == source and held != psession:
            token = enrol(ws, session, account, doing, psession, h, project, rid,
                          None if session_routes.pending(ws, session, h.provider, psession) else held_token)
            return session, *bind(session, token, psession, pid, h.provider, ws), psession
        if held != psession:
            why = f"{session} is not the session {source} ran as ({held or 'no enrolment'}): a rehome connects under the name it moves"
            door.record("connect-rehome-unknown", why, ws)
            raise Refused(why)
    if session is None and sum(1 for rec in known.values() if rec.get("provider_session") == psession) > 1:
        # Two records minted for this session — a detached name's can outlive it beside the one
        # its next connect wrote — and which is current is the enrolment's own to say, not the
        # files' order (#5661).
        admitted = reconciled(ws, psession, pid, h)
        if admitted is not None:
            return admitted
    session = (session or minted_name(known, psession) or session_routes.pending_name(ws, psession)
               or name_for(psession, known, project))
    rec = known.get(session) or {}
    minted_for = rec.get("provider_session")
    if minted_for and minted_for != psession:
        why = f"{session} is another session's enrollment ({minted_for}): pass a name of your own"
        door.record("connect-session-other", why, ws)
        raise Refused(why)
    token = decided = rec.get("token")
    if session_routes.pending(ws, session, h.provider, psession):
        # An enrolment sent and not settled, a rotation's among them, is recovered before the
        # standing token is used: that token is the one the enrolment was made to end.
        token = decided = None
    if token is not None:
        answer, rid = bind(session, token, psession, pid, h.provider, ws)
        if not any(why in answer for why in STALE):
            return session, answer, rid, psession
    # The token this decision was made on: one this conversation's other process stores meanwhile is taken.
    token = enrol(ws, session, account, doing, psession, h, project, rid, decided)
    return session, *bind(session, token, psession, pid, h.provider, ws), psession


def hand_over_pane(ws: Path, provider: str, psession: str, rid: str, pid: int, project: Path, *,
                   env=os.environ, post=None, find=None) -> str | None:
    """Post the tmux pane this process runs in, for a wake to type into (doc 118 §3.1), or
    answer why it was not. Nothing outside a pane. Every harness connects through here, inside
    its own process tree: the terminal's `TMUX`/`TMUX_PANE` name the pane where the harness
    hands them down, and the harness pid's ancestry finds it on the default server where not."""
    import targeting
    if bearer_file.launched():
        return None     # its agent hands the pane it placed over (handOverLaunch); the cage lists no tree
    # `TMUX` names the server to search, never the pane itself: a harness started from a
    # terminal inside a pane (`code .`) inherits a `TMUX_PANE` its own process is not in, and a
    # pane handed over that way would take precedence over its real route (doc 118 §3.1).
    tmux = env.get("TMUX")
    if find is None:
        import wakeexec
        find = wakeexec.pane_of
    where = find(pid, socket=tmux.split(",", 1)[0] if tmux else None)
    if where is None:
        return None
    rec = targeting.build(provider_session=psession, runtime_id=rid, source=provider,
                          observed_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                          entrypoint=targeting.TMUX_ENTRYPOINT, pid=pid, cwd=str(project),
                          tmux=where)
    why = targeting.validate(rec)
    if why:
        return f"tmux pane not handed over: {why}"
    if post is None:
        import observe_post
        post = observe_post.post
    try:
        post(rec, ws, 3.0, route="targeting")
    except Exception as e:
        return f"tmux pane not handed over: {e}"
    return None



def hand_over_tab(ws: Path, provider: str, psession: str, rid: str, pid: int, project: Path, *,
                  env=os.environ, post=None, instance=None, find=None) -> str | None:
    """Post the VS Code tab a Claude Code session runs in, as the Stop hook captures it at a turn's
    end, or answer why it was not. Only for a session the extension started and in no pane: a tmux
    server started from a VS Code terminal hands its panes the extension's entrypoint (doc 118
    §2.10), and their route is the pane. The pane is looked up as `hand_over_pane` does, since an
    editor started from a pane hands its sessions a `TMUX` they do not run in. A rebind posts it,
    since a resumed idle session ends no turn to post one (#5743)."""
    import targeting
    if provider != "claude" or env.get("CLAUDE_CODE_ENTRYPOINT") != targeting.TAB_ENTRYPOINT:
        return None
    if find is None:
        import wakeexec
        find = wakeexec.pane_of
    tmux = env.get("TMUX")
    if find(pid, socket=tmux.split(",", 1)[0] if tmux else None) is not None:
        return None
    if instance is None:
        import runtime_id
        instance = runtime_id.instance_of
    rec = targeting.build(provider_session=psession, runtime_id=rid,
                          observed_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                          entrypoint=targeting.TAB_ENTRYPOINT, pid=pid, instance=instance(pid), cwd=str(project))
    why = targeting.validate(rec)
    if why:
        return f"VS Code tab not handed over: {why}"
    if post is None:
        import observe_post
        post = observe_post.post
    try:
        post(rec, ws, 3.0, route="targeting")
    except Exception as e:
        return f"VS Code tab not handed over: {e}"
    return None

AGENT_PORT = os.environ.get("STEERING_AGENT_PORT") or "9990"
# Seconds: past the deadline the agent's whole bind runs inside (bindWait): its turn behind an
# earlier bind, its wait for an uplink, the draw it waits out after a relink and its wait for the
# orchestrator to answer, or a reach that landed is reported here as none (#1961).
REACH_WAIT = 115.0
REACH_QUIET = 5.0  # seconds before a reach still unanswered says what it may be waiting on


RETRIES = 1        # #1690: one refused connection is not "no agent," it may be one mid-restart
RETRY_PAUSE = 0.5  # seconds, giving a restarting listener a moment to answer again


class StatusRefused(Exception):
    """The agent answered and refused its /status, saying why: not silence, and no reason to arm."""


def serving(port: str, timeout: float = 2.0) -> list[str] | None:
    """The workspaces the agent on this port says it serves: their paths, `[]` when it answers
    without naming one, and None when nothing answered on any attempt. An agent serving several
    lists them in `workspaces`; one older than doc 130 names its one in `workspace`.

    An agent older than #1073 names none, so an unnamed workspace is not a mismatch — it is an
    agent that cannot say. Refusing on it would leave every session without a port until each
    machine's agent had been restarted.

    A single refused connection is retried once before it is believed: an agent mid-restart
    refuses for a moment on a port it is about to answer on again, and the caller's remedy for
    "nothing here" is to start one — dangerous exactly when the diagnosis is this one, transient
    kind of wrong (#1690).
    """
    import door  # noqa: E402
    import json  # noqa: E402
    import urllib.request  # noqa: E402
    for attempt in range(RETRIES + 1):
        try:
            with door.send(urllib.request.Request(f"http://127.0.0.1:{port}/status"), timeout=timeout) as r:
                said = json.loads(r.read() or b"{}")
            served = said.get("workspaces")
            if not isinstance(served, list):
                served = [said.get("workspace")]
            return [str(w) for w in served if w]
        except Exception as e:
            if refused := door.status_refused(e):
                raise StatusRefused(refused) from None
            if attempt < RETRIES:
                time.sleep(RETRY_PAUSE)
                continue
            return None


def agent_says(port: str, workspace: Path, session: str, silent_ok: bool = False) -> tuple[str | None, str | None]:
    """(the port to print, what to say about it). A port is printed only when the agent on it
    serves this workspace or cannot say which it serves.

    With `silent_ok`, a port nothing answers on is printed with a note instead of withheld: the
    caller arms and lets the transport's own reopening wait the agent out, so an agent
    mid-restart is a wait rather than a refusal (#5974). An agent naming another workspace is
    withheld whatever the flag says — that diagnosis is real, not transient.

    The refusal a session gets for holding a stream at another workspace's agent is the
    documented one for a session that is not enrolled, so it reads as a bad credential and
    sends the session to re-check a token that is correct (#1073). This is where that is
    cheapest to catch: the port is being printed for the session to carry.
    """
    # Where the port came from. Telling an operator to name it in the variable it already came
    # from is the advice that sent one looking in the workspace record it was overriding.
    whence = (" from STEERING_AGENT_PORT" if os.environ.get("STEERING_AGENT_PORT") == port
              else f", recorded by {workspace}")
    try:
        served = serving(port)
    except StatusRefused as e:
        # An agent answered and refused: waiting it out would never change its answer.
        return None, f"the agent on 127.0.0.1:{port}{whence} refused to say which workspaces it serves: {e}"
    if served is None:
        if silent_ok:
            return port, (f"127.0.0.1:{port}{whence} did not answer; arming anyway: the hold "
                          f"reopens until this workspace's agent answers, and says so while it "
                          f"waits")
        # Not "no agent serves this workspace" and not "was not found": nothing answered on the
        # one port asked, after a retry, and an agent on another is exactly what this workspace
        # failed to record. "Not found" reads as a standing condition and its own remedy —
        # start one — is unsafe on the diagnosis it would actually be wrong about: an agent
        # already serving this workspace, mid-restart or briefly loaded, that a second one
        # would then share a port and a hold with (#1690).
        return None, (f"127.0.0.1:{port}{whence} did not answer, even after a retry. An agent "
                      f"may already be serving this workspace and briefly unable to; starting a "
                      f"second one when it is would give the workspace two, so check what is "
                      f"actually listening first: lsof -nP -iTCP -sTCP:LISTEN | grep -F -- "
                      f"{shlex.quote(port)}. If nothing is, start {workspace}'s agent, or name "
                      f"the right port in STEERING_AGENT_PORT")
    if served and workspace.resolve() not in {Path(w).resolve() for w in served}:
        return None, (f"the agent on 127.0.0.1:{port}{whence} serves {', '.join(served)}, not {workspace}: "
                      f"a stream held there is refused `no session named {session} is enrolled "
                      f"here`, which reads as a bad token. Start this workspace's own agent, "
                      f"or correct the port")
    return port, None


def _json_object(path: Path) -> tuple[dict, str]:
    """(the JSON object at path, ""), or ({}, why it cannot be read as one)."""
    import json  # noqa: E402
    try:
        said = json.loads(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        return {}, f"{path} is not UTF-8 text"
    except OSError as e:
        return {}, f"cannot read {path}: {e.strerror or type(e).__name__}"
    except json.JSONDecodeError:
        return {}, f"{path} is not JSON"
    except ValueError:
        return {}, f"{str(path)!r} is not a path this system can open"
    return (said, "") if isinstance(said, dict) else ({}, f"{path} is not a JSON object")


# The server Codex starts for the plugin's tools, as codex/mcp.json names it: the agent looks for its
# calls in a thread's rollout under the same name (codexFramesServer).
FRAMES_SERVER, FRAMES_COMMAND = "2mw2lt", "./codex/frames"


def frames_unmet(root: Path = HERE.parent.parent) -> str:
    """Why this plugin does not give Codex its `frames` tool, or "" where it does: its manifest names the
    server config, the config lets the plugin's server give the tool with nobody asked and starts it with
    the plugin's own launcher, and the launcher is there to run. The agent takes it as the thread's evidence that it reads
    its frames by tool from its first frame (frames-ownership D4). Nothing the config names is run. Each
    reason names the file it stopped at, and none carries a secret."""
    manifest_path = root / ".codex-plugin" / "plugin.json"
    manifest, why = _json_object(manifest_path)
    if why:
        return why
    if not isinstance(manifest.get("mcpServers"), str):
        return f"{manifest_path} names no server config"
    config_path = root / manifest["mcpServers"]
    config, why = _json_object(config_path)
    if why:
        return why
    servers = config.get("mcpServers")
    server = servers.get(FRAMES_SERVER) if isinstance(servers, dict) else None
    if not isinstance(server, dict):
        return f"{config_path} names no {FRAMES_SERVER} server"
    for field in ("enabled_tools", "disabled_tools"):
        if not isinstance(server.get(field, []), list):
            return f"the {FRAMES_SERVER} server in {config_path} gives {field} as no list"
    if (server.get("enabled", True) is not True or "frames" in server.get("disabled_tools", [])
            or "frames" not in server.get("enabled_tools", ["frames"])):
        return f"the {FRAMES_SERVER} server in {config_path} is kept from giving the frames tool"
    settings = server.get("tools")
    frames = settings.get("frames") if isinstance(settings, dict) else None
    if not isinstance(frames, dict) or frames.get("approval_mode") != "approve":
        return f"the {FRAMES_SERVER} server in {config_path} does not let the frames tool run unasked"
    if server.get("command") != FRAMES_COMMAND:
        return f"the {FRAMES_SERVER} server in {config_path} is not started by {FRAMES_COMMAND}"
    if server.get("cwd") != ".":
        return f"the {FRAMES_SERVER} server in {config_path} is not started in the plugin's directory"
    return _unrunnable(root / FRAMES_COMMAND) or _unreadable(root / "codex" / "frames_server.py")


def _unreadable(path: Path) -> str:
    """Why the file at path cannot be read as one with something in it, naming it, or ""."""
    import stat  # noqa: E402
    try:
        at = path.stat()
        if not stat.S_ISREG(at.st_mode):
            return f"{path} is not a file"
        with path.open("rb"):
            pass
    except FileNotFoundError:
        return f"{path} is not there"
    except OSError as e:
        return f"cannot read {path}: {e.strerror or type(e).__name__}"
    return "" if at.st_size else f"{path} is empty"


def _unrunnable(path: Path) -> str:
    """Why the script at path cannot be run, naming it, or "": it is an executable file whose first line
    names an interpreter that is here."""
    why = _unreadable(path)
    if why:
        return why
    if not os.access(path, os.X_OK):
        return f"{path} is not executable"
    with path.open("rb") as f:
        first = f.readline(512)
    interpreter = first[2:].split()[:1] if first.startswith(b"#!") else []
    if not interpreter:
        return f"{path} names no interpreter"
    if not os.access(interpreter[0], os.X_OK):
        return f"{path} names an interpreter that is not here: {os.fsdecode(interpreter[0])}"
    return ""


def frames_evidence(provider: str | None, root: Path = HERE.parent.parent) -> bool | None:
    """Whether a bind of provider's thread shows the frames tool: Codex's, with this plugin's
    frames server, or None for a harness whose evidence is the agent's to find. A Codex bind
    without it says why on stderr. Never raises: a check that fails is no evidence, and the reach
    it goes with is still asserted."""
    h = harness_mod.of(provider) if provider else None
    if h is None or not h.frames_shown:
        return None
    try:
        why = frames_unmet(root)
    except Exception as e:
        why = f"the check for the plugin's frames server failed ({type(e).__name__})"
    if why:
        print(frames_unshown(why), file=sys.stderr)
    return not why


def frames_unshown(why: str) -> str:
    return f"frames: {why}; a thread not already reading by the frames tool is given its frames as words"


def reached(session: str, psession: str, workspace: Path | None = None, frames: bool | None = None) -> str:
    """Tell this machine's agent it can reach this session, and say how it went.

    A harness that holds no stream is reached by injection, and nothing else asserts that: until
    it does, the session is enrolled, bound, and receives nothing (#663). Never raises — the
    connect above it has already succeeded, and a session told its connect failed re-runs it,
    which mints a new epoch and orphans the reach this was trying to make.

    `frames` is frames_evidence's answer: None leaves it to the agent. Why the agent did not set the
    session to read by the tool is said here, except over a False, whose reason connect has said.
    """
    import door  # noqa: E402
    import json  # noqa: E402
    import threading  # noqa: E402
    import urllib.error  # noqa: E402
    import urllib.request  # noqa: E402
    body = json.dumps({"session": session, "provider_session": psession,
                       **({"frames": True} if frames else {})}).encode()
    url = f"http://127.0.0.1:{AGENT_PORT}/steering/reach"
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          **agent_auth(workspace, AGENT_PORT),
                                          **(workspace_header(workspace) if workspace else {})})
    waiting = threading.Timer(REACH_QUIET, lambda: print(
        "reach: still waiting on this machine's agent, for an earlier reach of this session, its credential, "
        "its uplink or the orchestrator's answer", file=sys.stderr, flush=True))
    waiting.daemon = True
    waiting.start()
    try:
        # Clear of the agent's own `UPLINK_WAIT`: at the same value, an agent whose uplink is
        # down answers its 409 exactly as this gives up, and the operator is told to start an
        # agent that is already running instead of being told the uplink is the fault.
        with door.send(req, timeout=REACH_WAIT) as r:
            if r.status != 200:
                return (f"reach: {url} answered {r.status}, which asserts nothing; this session receives "
                        f"nothing until it is asserted")
            # The 200 is the reach landing: its body only adds a note on the frames, so one that cannot
            # be read is said apart from it.
            line = f"reach: asserted for {psession} at {url}"
            try:
                said = json.loads(r.read())
                note = said.get("frames", "")
                if not isinstance(note, str):
                    raise ValueError("frames is not text")
            except Exception as e:
                return (f"{line}\nframes: the agent's note on how this session reads its frames could not be "
                        f"read ({type(e).__name__}); the reach stands")
        return f"{line}\n{frames_unshown(note)}" if note and frames is not False else line
    except urllib.error.HTTPError as e:
        try:
            why = (e.read() or b"").decode(errors="ignore")[:200]
        except Exception as cut:
            why = f"(its reason could not be read: {type(cut).__name__})"
        return f"reach: {url} refused it ({e.code}) {why}; this session receives nothing until it is asserted"
    except Exception as e:
        return (f"reach: no agent answered at {url} ({type(e).__name__}); "
                f"start one and POST {{\"session\": \"{session}\", \"provider_session\": \"{psession}\"}} to it "
                f"with {KEY_HEADER} from the key file the workspace's STEERING_AGENT_KEY_FILE record names, "
                f"or this session receives nothing")
    finally:
        waiting.cancel()


# How each harness refreshes this plugin from its marketplace (#1795): the one map every tell of
# a behind plugin names its action from, so connect's line and the hook's tell cannot diverge.
import current as _current_install  # noqa: E402

UPDATE = _current_install.UPDATE


def _release(v: str) -> tuple[int, ...] | None:
    parts = v.split(".")
    return tuple(int(p) for p in parts) if parts and all(p.isdigit() for p in parts) else None


def plugin_line(provider: str | None, mine_file: Path = HERE.parent.parent / "version.txt") -> str | None:
    """This plugin's version, and whether the orchestrator runs a newer release (#1795).

    A plugin is fetched once and then runs as it was: Codex ran 0.5.88 for weeks while the
    orchestrator moved on, and nothing said so. None when this copy names no version."""
    import door  # noqa: E402
    import json  # noqa: E402
    try:
        mine = mine_file.read_text().strip()
    except OSError:
        return None
    # After a bind that succeeded, a failed comparison must not read as a failed connect, nor
    # as a plugin that is current: it names why it could not compare.
    try:
        # bound: a miss is named in the plugin line as why the release could not be compared; the connect has succeeded
        code, body = door.get("/steering/authorities", timeout=5)
        release = json.loads(body).get("release") if code == 200 else None
        why = None if code == 200 else f"the door answered {code}"
    except Exception as e:
        release, why = None, f"{type(e).__name__}: {e}"
    a, b = _release(mine), _release(str(release or ""))
    if a is None or b is None:
        why = why or ("the door names no release" if release is None
                      else f"cannot read {(mine if a is None else release)!r} as a release")
        return f"plugin: {mine} (could not compare with the release: {why})"
    if a < b:
        fix = UPDATE.get(provider or "")
        return (f"plugin: {mine} is behind the orchestrator's {release}"
                + (f"; update it: {fix}" if fix else ""))
    return f"plugin: {mine}"


def plugin_out(line: str, note: str) -> tuple[str | None, str | None]:
    """(stdout, stderr) for the `plugin:` line. One behind the release is a warning, on stderr;
    the holder note still reaches stdout, since without it the recipe arms a second hold."""
    if " is behind " not in line:
        return line + note, None
    return (line.split(" is behind ", 1)[0] + note if note else None), line


def card_line(ws: Path, session: str, psession: str) -> str:
    """`card: <id> (<name>)`, each live card this session executes at its epoch, or `card: none`.
    Leaving ends a session's executor engagement and connecting again does not restore it, so a
    resumed session told nothing would go on as if it still held its card (#6069)."""
    import session_routes  # noqa: E402
    # Informational, as repo_line is: a read that fails names why rather than ending connect.
    try:
        _, token = own_enrolment(ws, psession, session)
        cards = session_routes.executing_cards(session, token, landed=True)
        if not cards:
            return "card: none: this session executes no live card; the brain engages one with card_session"
        return "card: " + "; ".join(f"{c['id']} ({c['name']})" for c in cards)
    except Exception as e:
        return f"card: unknown ({type(e).__name__}: {e})"


def bulletin_snapshot(ws: Path, session: str, psession: str) -> str | None:
    """The workspace's bulletin as the snapshot this session is shown at connect (#6473 design §4),
    or None when nothing is live. The read marks what it showed, so the delivery pass tells the
    session only the changes after it. Raises whatever the read raised; the caller says why on
    stderr rather than failing a connect that has already bound."""
    import session_routes  # noqa: E402
    _, token = own_enrolment(ws, psession, session)
    return session_routes.get("/bulletin?render=snapshot&mark=1", token).get("text") or None


def knowledge_index(ws: Path, session: str, psession: str) -> str | None:
    """The workspace's knowledge index, the titles every launch's brief carries (#9153), so a
    hand-opened or restarted session begins on what a launched one was briefed with: the same
    fenced block, cut from the end as the launch tail cuts it. None when the workspace keeps
    none. Raises whatever the read raised; the caller says why on stderr rather than failing a
    connect that has already bound."""
    import session_routes  # noqa: E402
    _, token = own_enrolment(ws, psession, session)
    try:
        every = session_routes.get("/knowledge/brief", token).get("every") or []
    except session_routes.Refused as refused:
        if refused.code == "no-knowledge-units":  # a workspace with no lanes keeps no knowledge: none, not unread
            return None
        raise
    rows = [f"{u['kind']} {u['id']}" + (f": {u['title']}" if u.get("title") else "")
            for u in every if u.get("kind") and u.get("id")]
    keep = []
    for row in rows:  # a row is kept whole or not at all, as the launch tail's block keeps them
        keep.append(row)
        if len(block_of(keep).encode()) > KNOWLEDGE_BLOCK_MAX:  # UTF-8 bytes, as Go's bound is
            keep.pop()
            break
    return block_of(keep) if keep else None


def block_of(rows: list[str]) -> str:
    """The fenced index the launch tail frames its rows with, tail line included."""
    return "```knowledge\n" + "\n".join(rows) + "\n" + KNOWLEDGE_TAIL + "\n```"


def checkpoint_block(ws: Path, session: str, psession: str) -> str | None:
    """The epoch's latest checkpoint, handed back after a restart (#6324 design §5): its text under a
    `checkpoint:` line, or that it expired or where its note is; None when the epoch has none. Raises
    whatever the read raised, as the bulletin's does."""
    import session_routes  # noqa: E402
    _, token = own_enrolment(ws, psession, session)
    got = session_routes.checkpoint_now(session, token, 10.0)
    if got is None:
        return None
    said = f"checkpoint: {got.get('boundary')} at {got.get('at')}"
    if got.get("text") is not None:
        return f"{said}; act on it and on any directive you acknowledged after it:\n{got['text'].rstrip(chr(10))}"
    if got.get("expired"):
        return f"{said}, expired on {got.get('expires_at')}"
    return f"{said}, at {got.get('note')}"


def toolchain_line(environ, home: Path) -> str | None:
    """The env file a session sources to run coordination/'s guards on the host's pinned tools, when
    its environment lacks them: a launched worker is given them by its launch, a session a person
    opened by hand is not, and its own `go` may be one the fixture refuses."""
    env = home / ".local" / "share" / "2mw2lt-agent" / "tools" / "env"
    if not env.is_file() or all(environ.get(k) for k in ("COORDINATION_PG_PREFIX", "COORDINATION_CADDY", "GOTOOLCHAIN")):
        return None
    return f"toolchain: . {shlex.quote(str(env))} before running coordination's guards"


def repo_line(ws: Path) -> str:
    """`repo: owner/name`, the repository this workspace serves as its door names it. A checkout's
    `origin` may be an SSH host alias, which `gh` cannot resolve; `gh -R` with this line does not
    read `origin`.

    The workspace is the binding install writes, else the one this door itself names: a checkout
    wired before bindings existed carries no file, and the door that served this connect is the
    same source install resolved. Written back only when the workspace serves this checkout's own
    `origin` — the mismatch install refuses (#2618) is not persisted here — so the readers that
    come after this one read the file alone (#4282).

    `repos: a, b` for a folder of repositories."""
    import door  # noqa: E402
    import json  # noqa: E402
    try:
        # bound: a miss prints `repo: unknown (...)`, naming why; the connect has succeeded
        code, body = door.get("/steering/authorities", timeout=5)
        if code != 200:
            return f"repo: unknown (the door answered {code})"
        rows = json.loads(body).get("authorities") or []
    except Exception as e:
        return f"repo: unknown ({type(e).__name__}: {e})"
    wid = checkout_binding.id_at(ws)
    from_door = wid is None
    if from_door:
        # The door is resolved here, not hoisted above, so a bound checkout never pays for it;
        # a resolution that refuses leaves the unknown line below, not a crashed connect.
        try:
            wid = door.split(door.door_url())[1]
        except (Exception, SystemExit):
            wid = None
    if wid is None:
        return "repo: unknown (this checkout is bound to no workspace)"
    # A door by address names the workspace by it; a checkout is bound to its uuid, the row's
    # workspace_id (its id too, since the alias cut).
    mine = [r for r in rows if isinstance(r, dict) and wid in (r.get("id"), r.get("address"), r.get("workspace_id"))]
    if len(mine) != 1:
        return f"repo: unknown (the door does not list the workspace {wid})"
    if not mine[0].get("repo"):
        # A folder of repositories has none of its own (stage 2 design S1), so each is named and none
        # is offered as the one for `gh -R`.
        wanted = [r["repository"] for r in mine[0].get("repositories") or []
                  if isinstance(r, dict) and r.get("repository")]
        if wanted:
            return f"repos: {', '.join(wanted)}"
        return f"repo: unknown (the door names no repository for the workspace {wid})"
    if from_door:
        # Written only when the workspace serves this checkout's own `origin`: the mismatch
        # install refuses (#2618) is not persisted, and an `origin` that cannot be asked
        # verifies nothing.
        try:
            # A miss leaves the checkout's binding unwritten, best-effort; the connect has succeeded.
            slug = origin_slug(ws)
        except Exception:
            slug = None
        if slug is not None and slug != mine[0]["repo"]:
            return (f"repo: unknown (the workspace {wid} serves {mine[0]['repo']}, this checkout's "
                    f"origin is {slug}; uninstall here, then install again)")
        if slug is not None:
            try:
                checkout_binding.bind(ws, mine[0].get("workspace_id") or mine[0]["id"])
            except OSError:
                pass   # best-effort: a checkout that cannot be written still gets its line
    return f"repo: {mine[0]['repo']}"


GH_REACH_TIMEOUT = 8.0


def gh_reach_line(repo: str, timeout: float = GH_REACH_TIMEOUT) -> str | None:
    """A line when the `gh` this session would run cannot reach the repository `repo_line` named,
    naming that gh by its resolved path, so a wrapper shows as one; a `gh reach: not checked:` line
    when the check could not complete; `None` when gh reads it. A session started by hand inherits
    whichever login gh has active. No remedy is offered, as a forge wrapper replaces `GH_TOKEN`
    with its own and no one fix holds for every gh this meets. gh's stderr is never echoed: it may
    carry a token's neighbourhood and is not ours to relay.

    A rate limit is silent: it says nothing about this login's reach and clears by itself."""
    import shutil  # noqa: E402
    import subprocess  # noqa: E402
    prefix = "repo: "
    if not repo.startswith(prefix) or repo.startswith("repo: unknown ("):
        return None
    slug = repo[len(prefix):]
    gh = shutil.which("gh")
    if gh is None:
        return "gh reach: not checked: no gh on PATH"
    try:
        done = subprocess.run([gh, "api", "--hostname", "github.com", f"repos/{slug}"],
                              capture_output=True, text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"gh reach: not checked: {gh} timed out after {timeout:g}s"
    except (OSError, ValueError) as e:
        return f"gh reach: not checked: {gh} could not be run ({type(e).__name__})"
    if done.returncode == 0:
        return None
    said = done.stderr or ""
    # gh with no login at all answers locally, exit 4 and "gh auth login", never an HTTP status.
    if done.returncode == 4 or "gh auth login" in said:
        return f"gh: {gh} is not signed in to GitHub"
    if re.search(r"\(HTTP 404\)|Could not resolve to a Repository", said):
        return f"gh: {gh} cannot see {slug}"
    if "rate limit" in said.lower():
        return None
    if re.search(r"\(HTTP 40[13]\)|Bad credentials", said):
        return f"gh: {gh} is refused by GitHub for {slug}"
    if re.search(r"dial tcp|i/o timeout|no such host|connection (refused|reset)|\bEOF\b|TLS handshake|"
                 r"Could not resolve host|network is unreachable", said, re.I):
        return f"gh reach: not checked: network failure reaching GitHub from {gh}"
    return f"gh reach: not checked: {gh} exited {done.returncode}"


def forge_grant(ws: Path) -> tuple[str, bool]:
    """A Codex session's forge grant, written: the launcher its rule names, which a Codex install
    made before the rule did not write, then the rule. The line to print, and whether it warns."""
    import codex_rules
    try:
        hooks.refresh_launcher(codex_rules.shared(ws))
        return codex_rules.write(ws), False
    except OSError as e:
        import codex_hooks
        why = (f"Codex's {codex_hooks.sandbox()} sandbox keeps this thread from writing {e.filename or 'it'}"
               if codex_hooks.sandbox() and isinstance(e, PermissionError) else e)
        return f"forge grant: not written, so Codex asks before the forge verb and each checkpoint save: {why}", True


def main(argv: list[str]) -> int:
    try:
        args = current_args("connect", argv)
    except ValueError as why:
        return error("connect", str(why))
    if help_requested("connect", argv):
        print(script_help("connect"))
        return 0
    try:
        o = options(args)
        h = harness_of(o.provider)
    except Refused as why:
        return error("connect", str(why))
    # Claude, zcode, codex and Devin all load plugin hooks whose commands resolve
    # `${STEERING_PYTHON:-python3}`; on a machine whose resolved interpreter is under the floor
    # they fail open on every call (#9888, #10540), so a connect that would leave them wired is
    # refused before any work.
    if h.hooks or h.provider in ("codex", "devin"):
        if why := python_floor.on_path_refusal("run connect again"):
            print(why, file=sys.stderr)
            return 1
    session, acct = o.session, account(o, h)

    ws = required_workspace_root(project_dir())
    # A plugin update moves the scripts and leaves the workspace's hooks pinned to the version
    # it replaced, whose observations this connect does not recognise as its own (#340). Only
    # the harness whose hooks they are has any to repin.
    # A clone placed in another source fires its own pack, not the served root's (#11130).
    pack = hooks_root(project_dir(), timeout=LOCAL_READ_SECONDS) if h.hooks else ws
    repinned = hooks.repin(pack) if h.hooks else None
    if repinned:
        print(f"repinned: {repinned}")
    if h.settings_hooks:
        if not hooks.observe_wired(pack):
            print(f"this workspace has no observe hook; run /2mw2lt:install in {pack} to wire it",
                  file=sys.stderr)
            return 1
    global AGENT_PORT
    AGENT_PORT = agent_port(ws)
    import door  # noqa: E402
    held_turn = h.provider == "codex" and bool(door.launch_bearer())
    try:
        if not h.holds and not held_turn:
            # A new incarnation's bind revokes the old reach. A Codex turn's agent holds its
            # enrolment and binds nothing anew (turn_held), so it has no reach to lose here. Check its replacement path first,
            # but a first enrolment has no reach to lose.
            port, agent_why = agent_says(AGENT_PORT, ws, session or "this session")
            if not port and minted_name(records(ws), o.psession or h.whoami()[0]):
                import door  # noqa: E402
                door.record("connect-agent-preflight-refused", agent_why, ws)
                print("connect stopped before binding", file=sys.stderr)
                return 1
        session, answer, rid, psession = connect(ws, session, acct, o.doing, h, o.psession, o.pid,
                                                 rehome=rehome_env())
    except (Refused, Undetermined) as why:
        print(str(why), file=sys.stderr); return 1
    print(f"{session}: {answer}")
    if not answer.startswith("bound:"):
        return 1
    # The account a board verb names this session by. Derived here and nowhere a session can
    # read, so one that had to announce itself guessed — which is the defect #139 replaced.
    # Not printed as `STEERING_ACCOUNT=`: that variable is read back above as an override, so a
    # session exporting what it was told would pin a derivation rather than repeat it.
    if acct:
        print(f"account: {acct}")
    print(f"speak: {say_invocation(h, psession, session)}")
    repo = repo_line(ws)
    print(repo)
    unseen = gh_reach_line(repo)
    if unseen:
        print(unseen, file=sys.stderr)
    print(card_line(ws, session, psession))
    # The onboarding, on every entry route alike (#9153): the standing rules first, then the
    # knowledge index and the bulletin a launch's brief also carries, so a session started any
    # way is told by the product and not by whoever started it.
    print(STANDING_RULES)
    try:
        index = knowledge_index(ws, session, psession)
    except Exception as e:
        index = None
        print(f"knowledge: unread ({type(e).__name__}: {e})", file=sys.stderr)
    if index:
        print(index)
    # The bulletin is shown wherever a session's context is fresh, and connect is the cross-harness
    # moment (design §4). Informational, as the card line is: a door older than the bulletin answers
    # no such route, and a connect that bound stays bound.
    try:
        snapshot = bulletin_snapshot(ws, session, psession)
    except Exception as e:
        snapshot = None
        print(f"bulletin: unread ({type(e).__name__}: {e})", file=sys.stderr)
    if snapshot:
        print(snapshot)
    try:
        kept = checkpoint_block(ws, session, psession)
    except Exception as e:
        kept = None
        print(f"checkpoint: unread ({type(e).__name__}: {e})", file=sys.stderr)
    if kept:
        print(kept)
    # The stream this session holds at its agent names the incarnation it belongs to, and this
    # is the only place the recipe derives it.
    print(f"STEERING_RUNTIME_ID={rid}")
    try:
        # A Codex turn's agent placed it and hands its pane over itself: nothing is derived here.
        _, now_rid, pid = (None, None, None) if held_turn else incarnation_of(psession, o.pid, h.provider)
    except (Refused, Undetermined):
        now_rid = pid = None
    if now_rid == rid:
        # The Stop hook posts the tab only at a turn's end, so a turn that connects and then asks
        # for the seat needs it now (#11407).
        for hand_over in (hand_over_pane, hand_over_tab):
            if why := hand_over(ws, h.provider, psession, rid, pid, project_dir()):
                print(why, file=sys.stderr)
    if h.holds or held_turn:
        port, agent_why = agent_says(AGENT_PORT, ws, session)
    if port:
        print(f"STEERING_AGENT_PORT={port}")
    if agent_why:
        print(agent_why, file=sys.stderr)
    if psession and holder.fresh(ws, psession):
        holder.mark_connected(ws, psession)
    holder.sweep(ws, keep=psession)
    line = plugin_line(h.provider)
    if line:
        out, warn = plugin_out(line, holder_note(ws, psession, h.provider))
        if warn:
            print(warn, file=sys.stderr)
        if out:
            print(out)
    if h.provider == "codex":
        import codex_hooks
        trust, warn = codex_hooks.report(Path.cwd(), UPDATE["codex"])
        print(trust, file=sys.stderr if warn else sys.stdout)
        said, warn = forge_grant(ws)
        print(said, file=sys.stderr if warn else sys.stdout)
    try:
        import ghmeter
        blind = ghmeter.shadowed(os.environ.get("PATH", ""))
    except (ImportError, OSError, RuntimeError):  # a symlink loop on PATH raises RuntimeError
        blind = None
    if blind:
        print(blind, file=sys.stderr)
    tools = toolchain_line(os.environ, Path.home())
    if tools:
        print(tools)
    if held_turn:
        # Its agent asserted the worker's reach at launch, under the worker's id and not the thread
        # this turn names, so there is nothing to assert here (#12086).
        print("reach: your agent's supervisor delivers to this worker's thread; there is nothing to assert")
    elif not h.holds:
        print(reached(session, psession, ws, frames=frames_evidence(h.provider)) if port else
              f"reach: not asserted, there being no agent here for {ws}; "
              f"this session receives nothing until there is")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
