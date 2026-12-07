#!/usr/bin/env python3
"""The Codex plugin's frames server (#12043, design decision 3): one stdio MCP server per thread,
serving `frames` only.

Codex names the calling thread on every call (`params._meta["x-codex-turn-metadata"].thread_id`)
and nothing else: the server starts in the plugin root with no thread or project in its
environment. So the thread comes from that metadata, its project from the first row of its own
rollout, and the enrolment from the token store of that project's workspace, never from the
model's arguments or this server's own directory. The read goes to the agent's loopback on the
session's enrolment token, and the agent has the daemon verify it; what a read returns is receipted
by the agent once the thread's rollout shows the model was given it whole, so this server
acknowledges nothing itself.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "steering"))
sys.path.insert(0, str(ROOT / "steering" / "enroll"))

import ack  # noqa: E402
from local_workspace import agent_request, workspace_root  # noqa: E402

PROTOCOL = "2025-06-18"
READ_TIMEOUT = 20.0
THREAD = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

TOOLS = [{
    "name": "frames",
    "description": "Read the steering frames waiting for this session, each with its daemon-written "
                   "from: line. A frame is receipted once you have been given it whole, so run no ack "
                   "for what it returns.",
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
}]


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


def project_of(rollout: Path) -> Path:
    """The working directory the thread's rollout records in its first row."""
    try:
        with rollout.open() as f:
            first = json.loads(f.readline())
    except (OSError, ValueError) as e:
        raise Refused(f"the first row of {rollout.name} could not be read: {e}")
    cwd = first.get("payload", {}).get("cwd") if first.get("type") == "session_meta" else None
    if not isinstance(cwd, str) or not cwd:
        raise Refused(f"the first row of {rollout.name} records no working directory")
    return Path(cwd)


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


def handle(method: str, params: dict) -> dict:
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", PROTOCOL),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "2mw2lt", "version": _version()}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        if params.get("name") != "frames":
            return {"content": [{"type": "text", "text": f"no tool {params.get('name')}"}], "isError": True}
        try:
            return {"content": [{"type": "text", "text": read(params)}]}
        except Refused as why:
            print(f"2mw2lt frames: refused: {why}", file=sys.stderr, flush=True)
            return {"content": [{"type": "text", "text": f"refused: {why}"}], "isError": True}
    raise ValueError(method)


def main() -> int:
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if "method" not in msg or msg.get("id") is None:   # a notification is never answered
            continue
        try:
            answer = {"jsonrpc": "2.0", "id": msg["id"], "result": handle(msg["method"], msg.get("params") or {})}
        except ValueError:
            answer = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": f"no method {msg['method']}"}}
        sys.stdout.write(json.dumps(answer) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
