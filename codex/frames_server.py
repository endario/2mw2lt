#!/usr/bin/env python3
"""The Codex plugin's frames server (#12043, design decisions 3 and 5): one stdio MCP server per
thread, serving `frames` and the typed seat, timer and checkpoint tools.

Codex names the calling thread on every call (`params._meta["x-codex-turn-metadata"].thread_id`)
and nothing else: the server starts in the plugin root with no thread or project in its
environment. So the thread comes from that metadata, its project from the first row of its own
rollout, and the enrolment from the token store of that project's workspace, never from the
model's arguments or this server's own directory. The read goes to the agent's loopback on the
session's enrolment token, and the agent has the daemon verify it; what a read returns is receipted
by the agent once the thread's rollout shows the model was given it whole, so this server
acknowledges nothing itself.

The typed tools are the Claude module's, read from its table (`tools.py`), and run through the same
Python clients the module runs, on the enrolment the thread holds. Codex asks the person before each
of them unless their settings approve it, as Claude's permission check does for the module; a
subagent's thread is refused, since the seat's verbs, a checkpoint and a timer are the session's own.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "steering"))
sys.path.insert(0, str(ROOT / "steering" / "enroll"))

import ack  # noqa: E402
import mcp_stdio  # noqa: E402
import tools  # noqa: E402
from local_workspace import agent_request, workspace_root  # noqa: E402

READ_TIMEOUT = 20.0
CLIENT_TIMEOUT = 50.0  # seconds; Codex gives a call 60 (mcp.json's tool_timeout_sec)
THREAD = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

FRAMES = {
    "name": "frames",
    "description": "Read the steering frames waiting for this session, each with its daemon-written "
                   "from: line. A frame is receipted once you have been given it whole, so run no ack "
                   "for what it returns.",
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
}


def table() -> dict | None:
    """The typed tools' table, or None, said on stderr, where the plugin's copy cannot be read."""
    try:
        return tools.table()
    except (OSError, ValueError) as e:
        print(f"2mw2lt frames: the typed tools' table could not be read: {e}", file=sys.stderr, flush=True)
        return None


def listed(table: dict | None) -> list[dict]:
    """Every tool, under the name the Claude module registers it by. A typed tool acts beyond this
    machine, so Codex's own approval asks for it unless it only reads."""
    def hints(read_only: bool) -> dict:
        return {"readOnlyHint": read_only, "openWorldHint": True}
    if table is None:
        return [FRAMES]
    return [FRAMES,
            {"name": "checkpoint", "description": table["checkpoint"]["description"],
             "inputSchema": table["checkpoint"]["inputSchema"], "annotations": hints(False)},
            *({"name": name, "description": t["description"], "inputSchema": tools.schema(t),
               "annotations": hints(bool(t.get("readOnly")))}
              for kind in ("seat", "timer") for name, t in table[kind].items())]


class Refused(Exception):
    """A read this server will not make, and why, in words the model and the person can act on."""


def _version() -> str:
    try:
        named = json.loads((ROOT / ".codex-plugin" / "plugin.json").read_text()).get("version")
        return named if isinstance(named, str) else ""
    except (OSError, ValueError):
        return ""


def thread_of(params: dict) -> str:
    """The thread the host says is calling, refused when it names none."""
    meta = params.get("_meta")
    turn = meta.get("x-codex-turn-metadata") if isinstance(meta, dict) else None
    thread = turn.get("thread_id") if isinstance(turn, dict) else None
    if not isinstance(thread, str) or not thread:
        raise Refused("the host named no calling thread in x-codex-turn-metadata, so this server "
                      "cannot tell whose frames to read")
    if not THREAD.match(thread):
        raise Refused(f"the host named thread {thread!r}, which is not a thread id")
    return thread


def codex_home() -> Path:
    named = os.environ.get("CODEX_HOME")
    return Path(named) if named else Path.home() / ".codex"


def rollout_of(thread: str, home: Path) -> Path:
    found = sorted((home / "sessions").glob(f"*/*/*/rollout-*-{thread}.jsonl"))
    if not found:
        raise Refused(f"no rollout of thread {thread} is under {home / 'sessions'}")
    return found[0]


def meta_of(rollout: Path) -> dict:
    """The session_meta row a thread's rollout opens with."""
    try:
        with rollout.open() as f:
            first = json.loads(f.readline())
    except (OSError, ValueError) as e:
        raise Refused(f"the first row of {rollout.name} could not be read: {e}")
    payload = first.get("payload") if isinstance(first, dict) and first.get("type") == "session_meta" else None
    return payload if isinstance(payload, dict) else {}


def project_of(rollout: Path) -> Path:
    """The working directory the thread's rollout records in its first row."""
    cwd = meta_of(rollout).get("cwd")
    if not isinstance(cwd, str) or not cwd:
        raise Refused(f"the first row of {rollout.name} records no working directory")
    return Path(cwd)


def subagent(rollout: Path) -> bool:
    """Whether the thread's rollout records that a subagent opened it."""
    source = meta_of(rollout).get("source")
    return isinstance(source, dict) and "subagent" in source


def workspace_of(project: Path) -> Path:
    try:
        return workspace_root(project, timeout=5)
    except Exception as e:
        raise Refused(f"{project} is in no workspace this server can find: {e}")


def enrolment_of(ws: Path, thread: str) -> tuple[str, str]:
    """The session and token of the enrolment stored for thread in the workspace."""
    mine = [rec for rec in ack.records(ws).values() if rec.get("provider_session") == thread]
    if not mine:
        raise Refused(f"no enrolment of thread {thread} is stored in {ws}; run connect.py in this thread first")
    return mine[0]["session"], mine[0]["token"]


def _opener():
    # The agent is on loopback: never a proxy's, which a Mac's system proxy captures.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def tell_agent(ws: Path, session: str, thread: str, line: str) -> None:
    """Put a refusal this server made in the agent's own log, beside the agent's refusals."""
    try:
        req = agent_request(ws, "/steering/module/log", {"session": session, "producer": thread, "line": line}, timeout=5)
        if req is not None:
            _opener().open(req, timeout=5).close()
    except Exception:
        pass


def ask_agent(ws: Path, session: str, token: str, thread: str) -> dict:
    """The agent's answer to a read, or Refused with the agent's own reason."""
    req = agent_request(ws, "/steering/codex/frames", {"session": session, "thread": thread}, timeout=5)
    if req is None:
        raise Refused(f"no agent key is held for {ws}, so this server cannot reach its agent")
    req.add_header("X-Steering-Session", token)
    try:
        with _opener().open(req, timeout=READ_TIMEOUT) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            why = json.loads(e.read()).get("refused")
        except (ValueError, AttributeError):
            why = None
        raise Refused(f"the agent refused the read ({e.code}): {why or e.reason}")
    except (OSError, ValueError) as e:
        raise Refused(f"the agent did not answer the read: {e}")


def render(answer: dict) -> str:
    """The read as the agent rendered it, which the agent checks the rollout shows the model whole."""
    text = answer.get("text")
    if not isinstance(text, str) or not text:
        raise Refused("the agent's answer carries no text to give the model")
    return text


def read(params: dict, home: Path | None = None) -> str:
    thread = thread_of(params)
    ws = None
    session = ""
    try:
        ws = workspace_of(project_of(rollout_of(thread, home or codex_home())))
        session, token = enrolment_of(ws, thread)
        return render(ask_agent(ws, session, token, thread))
    except Refused as why:
        if ws is not None:
            tell_agent(ws, session, thread, f"codex frames refused: {why}")
        raise


def run(argv: list[str], stdin: str | None, cwd: Path) -> tuple[int, str, str]:
    """One client, in the thread's own directory, where it finds the workspace itself."""
    try:
        r = subprocess.run(argv, input=stdin or "", cwd=cwd, capture_output=True, text=True, timeout=CLIENT_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise Refused(f"{Path(argv[1]).name} did not answer within {CLIENT_TIMEOUT:.0f} s, and what it sent may "
                      "have landed: read the state it changes before calling again")
    except OSError as e:
        raise Refused(f"{Path(argv[1]).name} could not be run: {e}")
    return r.returncode, r.stdout, r.stderr


def resending(argv: list[str], stdin: str | None, cwd: Path) -> tuple[int, str, str]:
    """A send whose answer was lost goes once more under the id the client printed."""
    r = run(argv, stdin, cwd)
    m = re.search(r"resend with --retry=([A-Za-z0-9-]+)\s*$", r[1])
    return run([*argv, f"--retry={m.group(1)}"], stdin, cwd) if m else r


def answered(r: tuple[int, str, str]) -> dict:
    code, out, err = r
    words = "\n".join(x for x in (out.strip(), err.strip()) if x) or f"the client exited {code} and said nothing"
    return {"content": [{"type": "text", "text": words}], **({} if code == 0 else {"isError": True})}


def tools_table() -> dict:
    known = table()
    if known is None:
        raise Refused("the plugin's typed tools' table could not be read")
    return known


def typed(name: str, args: dict, params: dict, home: Path | None = None) -> dict:
    """A typed tool's call, made through its Python client on the calling thread's enrolment."""
    thread = thread_of(params)
    ws = None
    session = ""
    try:
        rollout = rollout_of(thread, home or codex_home())
        if subagent(rollout):
            raise Refused(f"{name} is the session's own, never a subagent's")
        project = project_of(rollout)
        ws = workspace_of(project)
        session, _token = enrolment_of(ws, thread)
        table = tools_table()
        py = os.environ.get("STEERING_PYTHON") or sys.executable
        script = lambda client: str(ROOT / "steering" / "enroll" / client)  # noqa: E731
        if name == "checkpoint":
            return checkpointed(tools.checkpoint_call(table, args), py, script("checkpoint.py"), session, project)
        if name in table["seat"]:
            call = tools.seat_call(table, name, args)
            if "refused" in call:
                raise Refused(call["refused"])
            speaker = ["--provider", "codex", "--provider-session", thread]
            if call["client"] == "card":
                return answered(run([py, script("card.py"), "--lease", *speaker, *call["argv"]], None, project))
            verb = ["say"] if call["client"] == "say" else ["post", "/steering/brain/reply"]
            return answered(resending([py, script("lease.py"), *speaker, *verb], call["stdin"], project))
        call = tools.timer_call(table, name, args)
        if "refused" in call:
            raise Refused(call["refused"])
        argv = [py, script("timer.py"), session, *call["argv"]]
        return answered(resending(argv, call["stdin"], project) if "stdin" in call else run(argv, None, project))
    except Refused as why:
        if ws is not None:
            tell_agent(ws, session, thread, f"codex {name} refused: {why}")
        raise


def checkpointed(call: dict, py: str, script: str, session: str, project: Path) -> dict:
    """checkpoint.py: the text on stdin, and the lessons through a file of their own."""
    if "refused" in call:
        raise Refused(call["refused"])
    learned = None
    try:
        if "learned" in call:
            try:
                with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
                    learned = f.name
                    f.write(call["learned"])
            except OSError as e:
                raise Refused("the lessons could not be written to a file for checkpoint.py; nothing was sent") from e
        return answered(resending([py, script, session, call["boundary"],
                                   *(["--learned-file", learned] if learned else []),
                                   *(["--mirror", call["mirror"]] if "mirror" in call else []),
                                   *(["--card", call["card"]] if "card" in call else [])], call["text"], project))
    finally:
        if learned:
            Path(learned).unlink(missing_ok=True)


def handle(method: str, params: dict) -> dict:
    if method == "initialize":
        return mcp_stdio.initialized(params, _version())
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": listed(table())}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            if name == "frames":
                return {"content": [{"type": "text", "text": read(params)}]}
            known = table()
            if known is None or name != "checkpoint" and name not in known["seat"] and name not in known["timer"]:
                return {"content": [{"type": "text", "text": f"no tool {name}"}], "isError": True}
            if not isinstance(args, dict):
                raise Refused(f"{name}'s arguments are no object")
            return typed(name, args, params)
        except Refused as why:
            print(f"2mw2lt {name}: refused: {why}", file=sys.stderr, flush=True)
            return {"content": [{"type": "text", "text": f"refused: {why}"}], "isError": True}
    raise ValueError(method)


def main() -> int:
    mcp_stdio.serve(handle)
    return 0


if __name__ == "__main__":
    sys.exit(main())
