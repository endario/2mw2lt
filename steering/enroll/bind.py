#!/usr/bin/env python3
"""`bind.py [<session>]`: bind this incarnation to its enrollment.

A restarted process is a new incarnation, and a directive queued for the old one can only be
claimed by the old one. What a bind needs is derived from the running process — the session
id the harness exports and the runtime id of the harness process, which is the same identity
the observation hooks send — so this reads no registry.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

sleep = time.sleep

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import machine_harness as harness  # noqa: E402
import hooks  # noqa: E402
from process_probe import Undetermined  # noqa: E402
import runtime_id  # noqa: E402
import bearer_file  # noqa: E402
from local_workspace import required_workspace_root  # noqa: E402
from ack import records, token_path, valid_token  # noqa: E402
from verb_help import current_args, error, help_requested, script_help  # noqa: E402

class Refused(Exception):
    """What the caller should be told, and why nothing was sent."""

    def __init__(self, message: str, *, check: str = "incarnation-refused"):
        super().__init__(message)
        self.check = check


class Unclaimed(Refused):
    """No harness says this process is its session, and none was named."""


def pid_arg(value: str) -> int:
    try:
        if not value.isascii() or not value.isdecimal():
            raise ValueError
        pid = int(value)
    except ValueError:
        raise Refused("--pid takes the harness process's own pid") from None
    return pid


def enrollments(ws: Path) -> dict[str, str]:
    return {name: rec["token"] for name, rec in records(ws).items()}


# A listing call fails transiently on a loaded machine — a fork refused by a full process
# table, a `ps` starved past its timeout — and one that used to end the walk silently came
# back empty on #3248's CI, a refusal with nothing to pick from. Retried, and what still
# cannot be listed is carried as a line, so the walk is never silently shorter than the tree.
PS_ATTEMPTS = 3
PS_PAUSE = 0.2


def ancestry(limit: int = 8) -> list[str]:
    """This process and its forebears as `<pid> <command>`, for an operator picking a `--pid`.

    An ancestor that is gone when listed (exit 1, no output) ends the walk; a listing that
    failed some other way is retried, then carried as `<pid> not listed: <why>`. A sandboxed
    launch's cage lists none."""
    if bearer_file.launched():
        return ["    (a sandboxed launch's cage lists no process; its agent names the one it placed)"]
    out, pid = [], os.getpid()
    for _ in range(limit):
        entry, ppid, why = "", None, ""
        for attempt in range(PS_ATTEMPTS):
            try:
                r = subprocess.run(["ps", "-o", "ppid=,args=", "-p", str(pid)], capture_output=True, text=True, timeout=runtime_id.PS_PATIENT)
            except (OSError, subprocess.TimeoutExpired) as e:
                why = f"{type(e).__name__}: {e}"
            else:
                if r.returncode == 1 and not r.stdout.strip():
                    why = r.stderr.strip() or "no such process"  # the walk's natural end; no retry
                    break
                parts = r.stdout.strip().split(None, 1)
                if len(parts) == 2 and parts[0].isdigit():
                    entry, ppid = parts[1][:100], int(parts[0])
                    break
                why = f"exit {r.returncode}: {(r.stderr or r.stdout).strip()[:120]}"
            if attempt + 1 < PS_ATTEMPTS:
                sleep(PS_PAUSE)
        out.append(f"    {pid} {entry}" if entry else f"    {pid} not listed: {why}")
        if ppid is None or ppid <= 1:
            break
        pid = ppid
    return out


def identity(pid: int, provider: str, psession: str | None = None) -> str | None:
    """The runtime id of `pid` serving `psession`."""
    return harness.of(provider).runtime(pid, psession, runtime_id.PS_PATIENT)


def identified() -> str:
    """The provider of the one harness that says this process is its session."""
    try:
        return harness.identify().provider
    except harness.Unclaimed as why:
        raise Unclaimed(f"{why}: pass --provider <{'|'.join(harness.PROVIDERS)}> with "
                        "--provider-session <this session's id> and --pid <the harness process>") from None
    except harness.NotIdentified as why:
        raise Refused(f"{why}: name the one you mean with --provider") from None


def fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


def incarnation(psession: str | None = None, pid: int | None = None,
                provider: str | None = None) -> tuple[str, str]:
    """(provider session, runtime id) of the process this runs inside — what `bind:` names."""
    psession, rid, _ = incarnation_of(psession, pid, provider)
    return psession, rid


def incarnation_of(psession: str | None = None, pid: int | None = None,
                   provider: str | None = None) -> tuple[str, str, int]:
    """`incarnation`, with the harness pid the runtime id was derived from. With no provider named,
    the one harness that says this process is its session is asked."""
    provider = provider or identified()
    if provider not in harness.PROVIDERS:
        raise Refused(f"{provider} is not a provider: one of {', '.join(harness.PROVIDERS)}",
                      check="incarnation-provider-invalid")
    # Asked of the harness rather than read here: which session this process is, and which
    # process serves it, are facts about the harness and it is the one place that owns them.
    h = harness.of(provider)
    mine, its_pid = h.whoami()
    exports = h.exports
    psession = psession or mine or ""
    if not psession and provider == "zcode" and harness.zcode_unbound:
        # Its binding was looked for and refused: that reason, not a missing export, is why.
        raise Refused(f"this zcode session names no session: {harness.zcode_unbound}",
                      check="incarnation-session-missing")
    if not psession:
        # Every argument this names is one both commands accept. A message that asks for a flag
        # the entry point rejects is a dead end, and that is what the owner walked into (#543).
        raise Refused(
            f"this process is no {provider} session: pass "
            f"--provider <{'|'.join(p for p in harness.PROVIDERS if p != provider)}> with "
            "--provider-session <this session's id> and --pid <the harness process>"
            if exports else
            f"a {provider} session is not exported to this process: pass --provider-session "
            f"<the thread id> and --pid <the harness process>", check="incarnation-session-missing")
    pid = pid or its_pid or (h.harness_pid(psession) if h.harness_pid is not None else None)
    if pid is None:
        # Named per harness rather than by Claude's variable: every self-describing harness
        # reached this branch and was told to look for `CLAUDE_PID`.
        raise Refused(f"no live {provider} harness process for {psession}: "
                      + "pass --pid <the harness process>, one of\n" + "\n".join(ancestry()),
                      check="incarnation-process-missing")
    rid = identity(pid, provider, psession)
    if rid is None and runtime_id.unwitnessed and bearer_file.launched():
        raise Refused(f"no runtime id for pid {pid}: {runtime_id.unwitnessed}", check="incarnation-runtime-missing")
    if rid is None:
        raise Refused(f"no runtime id for pid {pid}: it is not the harness process, or this node has no id",
                      check="incarnation-runtime-missing")
    return psession, rid, int(pid)


# The remedy for an Antigravity conversation whose app's account is none the workspace can name.
ANTIGRAVITY_REMEDY = ("sign the Antigravity app in to an account this workspace has, or add this one to "
                      "the workspace, then connect again")
# How long the agent is given to prove the app's account: userinfo, then the app's hub (agyAccountWait).
ANTIGRAVITY_ACCOUNT_WAIT = 40.0


def antigravity_account(ws: Path) -> str:
    """The account the Antigravity app this conversation runs in is signed in to, as this machine's
    agent proves it from userinfo and the app's own sign-in (design 12414 §3.2): a Google account id,
    never an email. Refused, naming the provider and the remedy, when the agent proves none; each
    refusal is recorded in the workspace's hook log by its check."""
    import door  # noqa: E402
    import local_workspace  # noqa: E402
    import urllib.error  # noqa: E402

    def refused(check: str, why: str) -> Refused:
        door.record("connect-" + check, why, ws)
        return Refused("antigravity: " + why, check=check)
    # bound: the workspace's own lookup budget, for the port its record names
    req = local_workspace.agent_request(ws, "/steering/antigravity/account", None, timeout=2.0)
    if req is None:
        raise refused("bind-account-unasked", f"which account the app is signed in to is the agent's to say, and no key "
                                              f"for {ws}'s agent is held here; start this workspace's agent, then connect again")
    try:
        with door.send(req, timeout=ANTIGRAVITY_ACCOUNT_WAIT) as r:
            answer = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            said = json.loads(e.read() or b"{}")
        except ValueError:
            said = {}
        why = (said.get("refused") if isinstance(said, dict) else None) or "no reason given"
        if e.code != 409:  # the agent refused the ask itself, its key or its route, not the app's account
            raise refused("bind-account-unasked", f"this workspace's agent refused to say which account the app is "
                                                  f"signed in to ({e.code}: {why})") from None
        raise refused("bind-account-unproved", f"the account the app is signed in to is unproved ({why}); "
                                               f"{ANTIGRAVITY_REMEDY}") from None
    except (OSError, ValueError) as e:
        raise refused("bind-account-unasked", f"this workspace's agent did not say which account the app is signed in to "
                                              f"({type(e).__name__}); start it, then connect again") from None
    account = answer.get("account_id") if isinstance(answer, dict) else None
    if not isinstance(account, str) or not account:
        raise refused("bind-account-unproved", f"the agent answered without naming the app's account; {ANTIGRAVITY_REMEDY}")
    return account


def _codex_account(ws: Path | None) -> str | None:
    import codex_proxy  # noqa: E402
    return codex_proxy.auth_account(harness.of("codex").config_dir() / "auth.json")


def _proxied_account(ws: Path | None) -> str | None:
    import codex_proxy  # noqa: E402
    return codex_proxy.proxied_account(os.environ.get("ANTHROPIC_BASE_URL"))


def _app_account(ws: Path | None) -> str | None:
    anchor = Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    # bound: the same lookup budget as bind's own workspace read
    return antigravity_account(ws or required_workspace_root(anchor, timeout=2.0))


# Where a bind reads the account a session spends from, by its harness: Codex's auth file, a Claude
# Code session's Codex proxy, or the Antigravity app's sign-in as the agent proves it. A harness
# without a row binds no account.
ACCOUNT_OF = {"codex": _codex_account, "claude": _proxied_account, "antigravity": _app_account}


def account_identity(provider: str, ws: Path | None = None) -> str | None:
    """The account the session spends from, as ACCOUNT_OF reads it for its harness, None where it
    names none.

    The bearer credential stays in Codex's auth file.  Its opaque account identifier is already
    the key usage readings carry, and is the only part a bind needs to make a cross-node join.
    """
    read = ACCOUNT_OF.get(provider)
    return read(ws) if read else None


def bind(session: str, token: str, psession: str | None = None,
         pid: int | None = None, provider: str | None = None, ws: Path | None = None) -> tuple[str, str]:
    """(Go's answer to the bind, the runtime id it named). The caller gets the id back
    because the stream this session holds at its agent carries it too (doc 35 §2), and nothing
    else in the recipe derives it."""
    provider = provider or identified()
    ps, rid = incarnation(psession, pid, provider)
    import session_routes  # noqa: E402
    return session_routes.bind(session, token, provider, ps, rid, account_identity(provider, ws)), rid


def main(argv: list[str]) -> int:
    try:
        args = current_args("bind", argv)
    except ValueError as why:
        return error("bind", str(why))
    if help_requested("bind", argv):
        print(script_help("bind"))
        return 0
    psession = pid = session = None
    provider = None
    while args and args[0].startswith("-"):
        flag = args.pop(0)
        if flag not in ("--provider-session", "--provider", "--pid"):
            return error("bind", f"no such flag: {flag}")
        if not args or args[0].startswith("-"):
            return error("bind", f"{flag} takes a value")
        value = args.pop(0)
        if flag == "--provider-session":
            psession = value
        elif flag == "--provider":
            if value not in harness.PROVIDERS:
                return error("bind", f"{value} is not a provider: one of {', '.join(harness.PROVIDERS)}")
            provider = value
        elif flag == "--pid":
            try:
                pid = pid_arg(value)
            except Refused as why:
                return error("bind", str(why))
    if args:
        session = args.pop(0)
    if args:
        return error("bind", "one session name at most")

    # bound: workspace lookup before a bind; a miss exits 'machine is busy' and nothing is bound (#13007)
    ws = required_workspace_root(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()), timeout=2.0)
    known = enrollments(ws)
    if session is None:
        if len(known) != 1:
            return fail(f"{ws} has no enrolled session; enroll first" if not known
                        else f"name the session: {ws} holds tokens for {', '.join(sorted(known))}")
        session = next(iter(known))
    if session not in known:
        return fail(f"no stored token for {session} in {ws}: enroll first, storing it with ack.py --store")

    try:
        answer, rid = bind(session, known[session], psession, pid, provider, ws)
    except (Refused, Undetermined) as why:
        return fail(str(why))
    print(answer)
    if not answer.startswith("bound:"):
        if "not an observed candidate" in answer:
            print(f"steering has seen no observation from this incarnation: check the hooks "
                  f"({hooks.PYTHON_FORM} {HERE / 'hooks.py'} show {ws}) and run this again.",
                  file=sys.stderr)
        elif "that incarnation is bound to" in answer:
            print(f'restart this session, then run {hooks.PYTHON_FORM} {HERE / "bind.py"} {session}',
                  file=sys.stderr)
        return 1
    print(f"STEERING_RUNTIME_ID={rid}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
