#!/usr/bin/env python3
"""`promote.py`: take the steering role for this session.

It takes no session name. Doc 28: this session's identity is the provider session the
harness exports, the enrollment minted for it is found by that, and the name on the
attachment is the one the door resolves from its credential. Naming the holder by hand is
how one session came to show two identities (#193).

The seat is Go's, taken only while it is vacant (go-unit8-seat-design.md §2), or, with
`--take-over`, from its holder when Go admits it; the brain skill passes it only when the person
typed the skill. `--vacant` is the Mac app's opening (#12502): it takes only a vacant seat, as no flag
does, and refuses beside `--take-over`, so a prompt the person merely pressed Return on never moves
a seat someone took after the app read it.
"""
from __future__ import annotations

import json
import sys
import urllib.error
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))
import os  # noqa: E402

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "enroll"))
from bind import incarnation_of, records  # noqa: E402
import local_workspace  # noqa: E402
from local_workspace import required_workspace_root  # noqa: E402
import door  # noqa: E402
import hooks  # noqa: E402
import session_routes  # noqa: E402
import holder as plugin_holder  # noqa: E402

USAGE = "usage: promote.py [--take-over | --vacant]"


def refuse(why: str) -> None:
    print(f"refused: {why}", file=sys.stderr)
    raise SystemExit(1)


def enrollment(ws: Path) -> tuple[dict, "machine_harness.Harness"]:
    """The stored enrollment this session may attach under — its own, and no other.

    The provider session the harness exports is the identity; `connect.py` writes it beside
    the token it stored, so the record that names it is the one minted for this session.
    Never whichever record happens to be stored — the same rule `disconnect.py` follows, and
    for the same reason: a stored token that does not say which session it was minted for
    could belong to any of them, and attaching under it is #193 exactly.
    """
    # The harness's own answer, never the inherited variable: a session started inside another
    # carries the parent's `CLAUDE_CODE_SESSION_ID` and must not attach under it (#6500).
    import machine_harness
    try:
        harness = machine_harness.identify()
    except machine_harness.NotIdentified as why:
        refuse(f"{why}. The role is taken from the session that connected.")
    psession = (harness.session_id() or "").strip()
    known = records(ws)
    if not known:
        refuse(f"{ws} holds no enrollment. The role is taken by a session steering knows: "
               f"run /2mw2lt:connect first.")
    mine = [r for r in known.values() if psession and r.get("provider_session") == psession]
    if len(mine) == 1:
        return mine[0], harness
    whose = psession or "this harness exports no session id"
    refuse(f"no enrollment in {ws} was minted for this session ({whose}); it holds "
           f"{', '.join(sorted(known))}. Run /2mw2lt:connect. If a stored token predates "
           f"this and names no session, /2mw2lt:disconnect then /2mw2lt:connect replaces it "
           f"with one that does.")


# Seconds the agent's reading may take: its tmux and process reads, then the record's post to the door.
TERMINAL_WAIT = 15.0


def read_terminal(ws: Path, session: str, psession: str, provider: str) -> str:
    """One line naming the terminal app this machine's agent read showing this session's tmux pane, or
    why none was read. The door's takeover check admits a pane only where a terminal was read
    (seat-from-a-pane §2), and the agent posts the reading itself on the machine's credential: this
    names the session and the harness process its runtime is derived from. Never raises, since the
    door decides whether the seat moves and a reading not taken is only said."""
    if door.launch_bearer():
        # A sandboxed launch's pid sits under the process its start placed, which the agent reads as
        # another runtime's; its provenance keeps it from the seat whatever is read.
        return "no terminal read: a sandboxed launch's session is not read"
    try:
        psession, rid, pid = incarnation_of(psession, None, provider)
    except Exception as e:
        return f"no terminal read: {e}"
    try:
        ask = {"session": session, "provider_session": psession, "runtime_id": rid, "pid": pid}
        # bound: finding this machine's agent; a miss is said and the seat is still asked for
        req = local_workspace.agent_request(ws, "/steering/surface/terminal", ask, timeout=1.0)
        if req is None:
            return "no terminal read: no agent key is held for this workspace"
        with door.send(req, timeout=TERMINAL_WAIT) as r:
            return f"terminal read: {json.loads(r.read() or b'{}').get('terminal')}"
    except urllib.error.HTTPError as e:
        # An agent older than the route answers its mux's plain-text 404; every answer of its own is JSON.
        if "json" not in (e.headers.get("Content-Type") or ""):
            return f"no terminal read: this machine's agent does not read terminals ({e.code})"
        raw = e.read(500).decode(errors="replace").strip()
        try:
            why = json.loads(raw).get("refused") or raw
        except (ValueError, AttributeError):
            why = raw
        return f"no terminal read: {why}" if e.code == 409 else f"no terminal read: refused ({e.code}): {why}"
    except TimeoutError:  # urllib wraps a connect's timeout in URLError; a bare one is the answer's
        return f"no terminal read: the agent did not answer within {TERMINAL_WAIT:g}s"
    except Exception as e:
        return f"no terminal read: {type(e).__name__}: {e}"


def undecided(pack: Path, harness: "machine_harness.Harness") -> str:
    """What to tell a seat whose hook pack, at `local_workspace.hooks_root`, lacks the deciding hook; "" where
    it has one, or its harness reads none from the workspace's settings."""
    if not harness.settings_hooks:
        return ""
    try:
        if hooks.decides(pack):
            return ""
        why = f"{hooks.settings_path(pack)} runs no deciding hook"
    except Exception as e:  # unreadable settings run no hook of ours either
        why = f"the workspace's hooks could not be read ({e})"
    return (f"No hook here denies this seat a permission dialog: {why}. One left open stops your turn, and "
            "the fleet waits with it. Run /2mw2lt:install, which writes the hook.")


def main(argv: list[str]) -> int:
    if sorted(argv) == ["--take-over", "--vacant"]:
        print("refused: --vacant takes only a vacant seat, so it never runs with --take-over", file=sys.stderr)
        return 2
    if argv not in ([], ["--take-over"], ["--vacant"]):
        print(USAGE, file=sys.stderr)
        return 2
    take_over = argv == ["--take-over"]

    # The enrolment `connect.py` stored for this session lives in the workspace this session
    # runs in.
    anchor = Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    ws = required_workspace_root(anchor)
    # The hooks that fire for this session are a placed clone's own, though its workspace is the served root (#11130).
    pack = local_workspace.hooks_root(anchor)
    # A brain can hold hold.py's `exec` for as long as it runs the fleet without ever running
    # connect again — the skill only requires it once, on enrolling (#1875 round 2). `repin` is
    # its own no-op on a workspace with no settings to repair, so this costs nothing where the
    # harness carries no hooks. A malformed settings.local.json or unreadable launcher must not
    # turn a refresh nobody asked for into the reason this attach dies before it says anything
    # (#1875 round 3) — connect.py already carries this exposure; best-effort here too.
    try:
        hooks.repin(pack)
    except Exception as e:
        print(f"launcher refresh skipped: {e}", file=sys.stderr)
    rec, harness = enrollment(ws)
    session, token = rec["session"], rec["token"]
    try:
        seat = session_routes.read_seat(token)
        holder = seat.get("holder")
        if holder is not None and holder != session:
            if not take_over:
                refuse(f"{holder} holds the seat; the owner hands it on from the "
                       f"console, or {holder} hands it on itself")
            print(read_terminal(ws, session, rec["provider_session"], harness.provider), file=sys.stderr)
            session_routes.seat_take(session, token, int(seat["generation"]))
            print(f"took the seat over from {holder}", file=sys.stderr)
        if holder is None:
            print(read_terminal(ws, session, rec["provider_session"], harness.provider), file=sys.stderr)
            session_routes.seat_acquire(session, token, int(seat["vacancy_generation"]))
    except session_routes.Refused as e:
        refuse(f"Go did not seat {session}: {e}")
    except session_routes.Unsent as e:
        refuse(f"Go did not answer ({e}), so {session} may hold the seat: run promote.py again, "
               f"which reads the seat before taking it")
    print(f"SESSION={session}")
    print(f"\nSeated as {session}.")
    if missing := undecided(pack, harness):
        print(missing)
    if not harness.holds:
        print(f"{harness.provider} is reached by injection, so arm no hold.")
        return 0
    # Connect's own note on the plugin's hold, where it says to arm none (#4520, #5641).
    note = plugin_holder.note(ws, (harness.session_id() or "").strip(), harness.provider).removeprefix("; ")
    if note.endswith("arm no hold"):
        print(note[:1].upper() + note[1:] + ".")
        return 0
    print("Not answerable yet. Hold your stream at the local agent before the daemon will "
          "route to you — the recipe is in the /2mw2lt:brain skill, and the stream has to "
          "stay open for as long as you hold the role.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
