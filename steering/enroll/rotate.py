#!/usr/bin/env python3
"""`rotate.py [--as <account>] [--doing <text>] [<session>]`: replace this session's enrolment token.

For a token that has been disclosed. The enrollment is made again under the same name, which mints
a fresh token on a new epoch and leaves the old one resolving to nothing. The enrolment itself ends
the standing credential, so nothing is detached first.

A sandboxed launch's session holds no machine credential to enrol on, and what it holds of its
agent's is the launch's bearer: there, rotation asks the agent to re-mint that bearer, on the bearer
and the session's own token, and the one before admits nothing (#11546). `rotate.py --launch
<session>`, run on the machine outside any cage, asks the same of the agent on its key, for a
launched session that cannot ask itself.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from local_workspace import required_workspace_root  # noqa: E402
from ack import token_path  # noqa: E402
from bind import Refused, bind, incarnation, records  # noqa: E402
from process_probe import Undetermined  # noqa: E402
from connect import account, enrol, frames_evidence, harness_of, options, project_dir, reached  # noqa: E402
import hooks  # noqa: E402
import bearer_file  # noqa: E402
from verb_help import current_args, error, help_requested, script_help  # noqa: E402

LAUNCH_BEARER_PATH = "/steering/launch-bearer"


def rotate_launch_bearer(ws: Path, session: str | None) -> int:
    """Re-mint a sandboxed launch's bearer (#11546): this session's own, asked on the bearer and the
    session's token, from inside its launch; or, from the machine, the named launched session's, on
    the agent's key. The agent answers where the new one is kept, never the bearer, and nothing here
    prints one."""
    import json
    import os
    import urllib.error
    import urllib.request
    from local_workspace import KEY_HEADER, agent_key, agent_port, launch_process
    # bound: reads the workspace's agent port; a miss raises and the token is not rotated (#13007)
    port = agent_port(ws, timeout=2.0)
    if not port.isdigit():
        print("the agent serving this workspace names no port to ask", file=sys.stderr); return 1
    if bearer_file.launched():
        if not os.environ.get(bearer_file.FILE_ENV):
            print("this launch holds its bearer in its environment, as an agent before #11546 put it: a re-mint "
                  "would leave this session on a bearer that admits nothing. The seat retires and relaunches it, "
                  "or re-mints it from the machine with `rotate.py --launch <session>`", file=sys.stderr); return 1
        try:
            bearer = bearer_file.bearer()
            placed = launch_process()
        except OSError as why:
            print(f"the launch's bearer cannot be re-minted: {why}", file=sys.stderr); return 1
        name = placed.get("session")
        if not isinstance(name, str) or not name:
            print("this launch's agent names no session it enrolled, so there is no bearer of one to re-mint",
                  file=sys.stderr); return 1
        if session not in (None, name):
            print(f"{session} is not this launch's session ({name}): a launch re-mints only its own bearer",
                  file=sys.stderr); return 1
        token = records(ws).get(name, {}).get("token")
        if not isinstance(token, str) or not token:
            print(f"no stored token for {name} in {ws}, which a re-mint on the bearer carries", file=sys.stderr); return 1
        headers, body = {"Authorization": f"Bearer {bearer}", "X-Steering-Session-Credential": token}, b""
    else:
        if not session:
            print("name the launched session whose bearer to re-mint: rotate.py --launch <session>", file=sys.stderr); return 1
        key = agent_key(ws, port)
        if not key:
            print("this OS user holds no key of the agent serving this workspace", file=sys.stderr); return 1
        headers = {KEY_HEADER: key, "Content-Type": "application/json"}
        body = json.dumps({"workspace": str(ws), "session": session}).encode()

    # Loopback, never a proxy's, and never redirected: the bearer and the key leave for the agent alone.
    class Unredirected(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), Unredirected())
    req = urllib.request.Request(f"http://127.0.0.1:{port}{LAUNCH_BEARER_PATH}", data=body, method="POST", headers=headers)
    try:
        with opener.open(req, timeout=10) as answered:
            said = json.loads(answered.read())
    except urllib.error.HTTPError as e:
        try:
            why = json.loads(e.read()).get("refused")
        except (OSError, ValueError, AttributeError):
            why = None
        print(f"the agent refused the re-mint ({e.code}): {why or 'no reason given'}", file=sys.stderr); return 1
    except (OSError, ValueError) as e:
        print(f"the agent could not be asked to re-mint the bearer: {e}", file=sys.stderr); return 1
    print(f"{said.get('session') or session}: its launch's bearer was re-minted; the one before admits nothing")
    print(f"the new one is kept in {said.get('file')}, mode 0600, and never in the session's environment")
    return 0



def connect_recovery(reason: str) -> int:
    print(reason, file=sys.stderr)
    print(script_help("connect"), file=sys.stderr)
    return 1


def main(argv: list[str]) -> int:
    try:
        args = current_args("rotate", argv)
    except ValueError as why:
        return error("rotate", str(why))
    if help_requested("rotate", argv):
        print(script_help("rotate"))
        return 0
    if args[:1] == ["--launch"]:
        if len(args) != 2 or args[1].startswith("-"):
            return error("rotate", "--launch takes one launched session's name")
        # bound: a local git rev-parse for the workspace root, which answers in milliseconds
        return rotate_launch_bearer(required_workspace_root(project_dir(), timeout=2.0), args[1])
    try:
        o = options(args)
        h = harness_of(o.provider) if o.provider else None  # a named provider is checked first
    except Refused as why:
        return error("rotate", str(why))
    # bound: a local git rev-parse for the workspace root, which answers in milliseconds
    ws = required_workspace_root(project_dir(), timeout=2.0)
    if bearer_file.launched():
        # A cage holds no machine credential to enrol on: what it can rotate is its launch's bearer.
        return rotate_launch_bearer(ws, o.session)
    try:
        h = h or harness_of(None)
    except Refused as why:
        return error("rotate", str(why))
    session, acct, doing = o.session, account(o, h), o.doing

    # Rotation reopens the hold through the same workspace launcher connect uses, and a session
    # rotating mid-seat may not have run connect since a plugin update moved past it (#1875
    # round 2) — `repin` is a no-op where this harness carries no hooks to repair. A malformed
    # settings.local.json or unreadable launcher must not turn a refresh nobody asked for into
    # the reason rotation dies before it says anything (#1875 round 3).
    if h.hooks:
        try:
            hooks.repin(ws)
        except Exception as e:
            print(f"launcher refresh skipped: {e}", file=sys.stderr)
    known = records(ws)
    try:
        psession, rid = incarnation(o.psession, o.pid, h.provider)
    except (Refused, Undetermined) as why:
        print(str(why), file=sys.stderr); return 1
    if session is None:  # only an enrollment minted for this session, as `disconnect.py` picks it
        mine = [n for n, rec in known.items() if rec.get("provider_session") == psession]
        if len(mine) != 1:
            print(f"name the session to rotate: {ws} holds no enrollment minted for this one"
                  f" ({', '.join(sorted(known)) or 'none stored'})", file=sys.stderr); return 1
        session = mine[0]
    if session not in known:
        return connect_recovery(f"no stored token for {session} in {ws}")
    minted_for = known[session].get("provider_session")
    if minted_for != psession:
        # A record stored by hand names no session it was minted for, and rotation ends an
        # enrollment before it makes one: unproven ownership would hand any session here the
        # power to end another's.
        print(f"{session} is not this session's enrollment"
              f" ({minted_for or 'it names no session it was minted for'})", file=sys.stderr); return 1

    try:
        token = enrol(ws, session, acct, doing, psession, h, rid=rid)
    except Refused as why:
        return connect_recovery(str(why))
    print(f"{session}: rotated, the previous token proves nothing now")
    print(f"the new token is the `token` field of {token_path(ws, session)}")
    try:
        answer, rid = bind(session, token, o.psession, o.pid, h.provider, ws)
    except (Refused, Undetermined) as why:
        print(f"{why}", file=sys.stderr); return 1
    print(f"{session}: {answer}")
    if not answer.startswith("bound:"):
        return 1
    if h.holds:
        print("the hold the previous token held was revoked with it: reopen the stream on the new one")
    else:
        # The same three facts revoke the standing hold here as in a connect, and a harness that
        # holds no stream has nothing to reopen — the reach is what it has instead (#663).
        print(reached(session, psession, ws, frames=frames_evidence(h.provider)))
    print(f"STEERING_RUNTIME_ID={rid}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
