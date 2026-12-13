#!/usr/bin/env python3
"""The Codex plugin's frames server (#12043, design decisions 3 and 5): one stdio MCP server per
thread, serving `frames` and the typed seat, timer and checkpoint tools. The Antigravity desktop app
starts it too, from the plugin's `mcp_config.json` (#12414 U6b).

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

The app starts one server for all its conversations and names the calling one on every call
(`params._meta["antigravity.google/conversation_id"]`, RECORD 1-T4). A `_meta` the model writes
reaches the server inside the call's arguments, where the table refuses it, and is never read as the
caller. The app keeps no rollout, so the conversation's workspace is the hub's own record of it
(`folders_of`). A conversation reads its frames through `frames` as a thread does, and the agent
receipts what it returned once the conversation's transcript shows the model was given it whole.

The app keeps the server running when the plugin is removed or replaced, and never closes its stdin
(RECORD 1-T6), so the app's server ends itself once its plugin directory is gone or another has taken
its place, or the hub that started it is gone (`watch`). A conversation's turn can go without the
tools while the server starts (RECORD 1-T13), so what only a call needs is imported at the call.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from local_workspace import Budget

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "steering"))
sys.path.insert(0, str(ROOT / "steering" / "enroll"))

import mcp_stdio  # noqa: E402
import tools  # noqa: E402
from local_workspace import LocalReadTimeout  # noqa: E402

READ_TIMEOUT = 20.0
HUB_TIMEOUT = 10.0
# What the reply's own way back needs out of the bound Codex keeps a call open (mcp.json's
# tool_timeout_sec, read by `tool_seconds`). A reply that lands after that bound is dropped: for a
# client that may already have sent, the model would never learn what it answered (#13123).
CALL_MARGIN_S = 5.0
# What a refusal's log line is given where the call it is about has spent its own bound — a client that
# used all that was left — taken out of CALL_MARGIN_S rather than the call's budget. It is one deadline
# for the line's lookups and its post, and each begins only with what it has left: a lookup's two reads
# each get the time it began with, so the line ends within twice this — 3 s, inside the margin — and a
# slow lookup leaves the post none. The line is then not posted.
LOG_SECONDS = 1.5
THREAD = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
APP_CONVERSATION = "antigravity.google/conversation_id"
APP_ROOT_CONVERSATION = "antigravity.google/root_conversation_id"
# The host this server was started for: the app's mcp_config.json says `--antigravity`.
HOST = "codex"
# Seconds between the app's server's checks that it is still its plugin's; the guard shortens it.
ORPHAN_POLL = float(os.environ.get("STEERING_FRAMES_ORPHAN_POLL") or 30.0)

FRAMES = {
    "name": "frames",
    "description": "Read the steering frames waiting for this session. A frame is receipted once "
                   "you have been given it whole, so run no ack for what it returns.",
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
    """`frames`, then every typed tool under the name the Claude module registers it by. A typed tool
    acts beyond this machine, so Codex's own approval asks for it unless it only reads."""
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


def tool_seconds() -> float:
    """How long Codex keeps one tool call open: mcp.json's `tool_timeout_sec` for this server. The app
    starts the same server from mcp_config.json, which names none, so it is held to this bound too."""
    try:
        named = json.loads((ROOT / "codex" / "mcp.json").read_text())["mcpServers"]["2mw2lt"]["tool_timeout_sec"]
        return float(named) if named > CALL_MARGIN_S else 60.0   # the number mcp.json named on 2026-12-13
    except (OSError, ValueError, KeyError, TypeError):
        return 60.0


def call_budget(began: float) -> Budget:
    """One call's budget: what Codex keeps the call open less the reply's way back, counted from `began`.
    Everything the call runs — each workspace lookup, the agent's read, each client — gets what is left
    (#13123): a client's chain of reads is longer than any call on a host slow enough, and a fixed wait
    shorter than the call still overran it when two clients ran or a lookup was slow. A read begun with
    none left, or still running at the end, raises `LocalReadTimeout` in those words."""
    from local_workspace import Budget
    return Budget(tool_seconds() - CALL_MARGIN_S,
                  "this call's own bound would end first, so call the tool again", started=began)


class Refused(Exception):
    """A read this server will not make, and why, in words the model and the person can act on."""


class Busy(Refused):
    """A local read that waited and missed: the read's own words, which say nothing else about the caller."""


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


class Caller(NamedTuple):
    """Who the host says is calling: `host` is the provider the call speaks as, `id` its thread or
    conversation, and `root` the conversation the app says it descends from."""
    host: str
    id: str
    root: str = ""


def caller_of(params: dict) -> Caller:
    """The caller the host names in the call's own `_meta`, refused when it names none. The model's
    arguments are never read for it."""
    meta = params.get("_meta")
    meta = meta if isinstance(meta, dict) else {}
    if APP_CONVERSATION in meta:
        conversation = meta[APP_CONVERSATION]
        if not isinstance(conversation, str) or not THREAD.match(conversation):
            raise Refused(f"the host named conversation {conversation!r}, which is not a conversation id")
        root = meta.get(APP_ROOT_CONVERSATION)
        return Caller("antigravity", conversation, root if isinstance(root, str) else "")
    if "x-codex-turn-metadata" not in meta:
        raise Refused("the host named no caller in its _meta (x-codex-turn-metadata's thread_id or "
                      f"{APP_CONVERSATION}), so this server cannot tell who is calling")
    return Caller("codex", thread_of(params))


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


def workspace_of(project: Path, budget: Budget | None = None) -> Path:
    """The workspace `project` is in, its lookup held to what the call (`budget`) has left, or to
    LOCAL_READ_SECONDS where no call bounds it."""
    from local_workspace import LOCAL_READ_SECONDS, workspace_root
    try:
        seconds = LOCAL_READ_SECONDS if budget is None else budget.left(f"the workspace lookup from {project}")
    except LocalReadTimeout:
        raise Busy(f"the workspace lookup from {project} was not begun: {budget.why}") from None
    try:
        return workspace_root(project, timeout=seconds)
    except LocalReadTimeout as e:
        # A read that waited says that and nothing about the checkout, or about connecting.
        raise Busy(str(e)) from None
    except Exception as e:
        raise Refused(f"{project} is in no workspace this server can find: {e}")


def enrolled(ws: Path, psession: str) -> tuple[str, str] | None:
    """The session and token of the enrolment stored for psession in the workspace, if there is one."""
    import ack
    mine = [rec for rec in ack.records(ws).values() if rec.get("provider_session") == psession]
    return (mine[0]["session"], mine[0]["token"]) if mine else None


def enrolment_of(ws: Path, thread: str) -> tuple[str, str]:
    """The session and token of the enrolment stored for thread in the workspace."""
    mine = enrolled(ws, thread)
    if mine is None:
        raise Refused(f"no enrolment of thread {thread} is stored in {ws}; run connect.py in this thread first")
    return mine


def agy_root() -> Path:
    return Path.home() / ".gemini" / "antigravity"


def hub_of(root: Path, parent: int) -> tuple[int, str]:
    """The port and token of the app's hub that started this server: the hub file naming this
    server's parent process, which is the hub itself (RECORD 1-T7), so no other hub's is taken."""
    daemon = root / "daemon"
    for f in sorted(daemon.glob("hub_*.json")):
        try:
            h = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(h, dict) or h.get("pid") != parent:
            continue
        port, token = h.get("httpPort"), h.get("csrfToken")
        if isinstance(port, int) and isinstance(token, str) and token:
            return port, token
    raise Refused(f"no hub file under {daemon} names this server's parent process ({parent}), so this server "
                  "cannot ask the app where the conversation runs")


def folders_of(conversation: str, root: Path, parent: int, timeout: float = HUB_TIMEOUT) -> list[Path]:
    """The folders the app's hub records the conversation in (`workspaceUris`), the ones the app hands
    its hooks as `workspacePaths` and connect.py, run in the conversation, stores its enrolment under.
    It is the one record this server can read: the app keeps no rollout, the server's directory and
    environment name no conversation (RECORD 1-T7), the hook payload never reaches it, and the
    conversation's brain directory and transcript record no folder."""
    import urllib.error
    import urllib.request
    from urllib.parse import unquote, urlparse
    port, token = hub_of(root, parent)
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/exa.language_server_pb.LanguageServerService/GetConversationMetadata",
        data=json.dumps({"conversationId": conversation}).encode(), method="POST",
        headers={"Content-Type": "application/json", "x-codeium-csrf-token": token})
    try:
        with _opener().open(req, timeout=timeout) as r:
            answer = json.loads(r.read())
    except urllib.error.HTTPError as e:
        # The hub's message is the app's to word and is never said; its code is.
        try:
            code = json.loads(e.read()).get("code")
        except (OSError, ValueError, AttributeError):
            code = None
        raise Refused(f"the app's hub refused the metadata of conversation {conversation} "
                      f"(HTTP {e.code}{', ' + code if isinstance(code, str) else ''})")
    except (OSError, ValueError) as e:
        raise Refused(f"the app's hub did not answer for conversation {conversation}: {e}")
    metadata = answer.get("metadata") if isinstance(answer, dict) else None
    uris = metadata.get("workspaceUris") if isinstance(metadata, dict) else None
    folders = [Path(unquote(urlparse(u).path)) for u in uris or [] if isinstance(u, str) and urlparse(u).scheme == "file"]
    if not folders:
        raise Refused(f"the app records conversation {conversation} in no workspace folder, so no enrolment of "
                      "it can be found; open it in the repository's project and connect it there")
    return folders


def _opener():
    # The agent is on loopback: never a proxy's, which a Mac's system proxy captures.
    import urllib.request
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def tell_agent(ws: Path, session: str, thread: str, line: str, budget: Budget | None = None) -> None:
    """Put a refusal this server made in the agent's own log, beside the agent's refusals. The line waits
    on the call's own time where the call has more than a log line's own, and on that otherwise: a refusal
    the call's bound caused is logged still, out of the call's margin."""
    from local_workspace import Budget, agent_request
    try:
        try:
            seconds = 5.0 if budget is None else budget.left("the agent's log")
        except LocalReadTimeout:
            seconds = 0.0             # the call's time is spent: the line's own wait is what it has
        held = Budget(max(LOG_SECONDS, seconds), "the log line's wait would end first, so it is not posted")
        req = agent_request(ws, "/steering/module/log", {"session": session, "producer": thread, "line": line},
                            budget=held)
        if req is not None:
            _opener().open(req, timeout=min(5.0, held.left("the agent's log"))).close()
    except Exception:
        pass


def ask_agent(ws: Path, session: str, token: str, thread: str, budget: Budget | None = None) -> dict:
    """The agent's answer to a read, or Refused with the agent's own reason. Under `budget` the agent's
    port and key are looked up, and the read waits, for what the call has left: a read begun with none
    is a Busy one, said as the read's own miss."""
    import urllib.error
    from local_workspace import agent_request
    try:
        req = agent_request(ws, "/steering/codex/frames", {"session": session, "thread": thread},
                            timeout=budget.left("the agent's port") if budget is not None else 5, budget=budget)
        wait = min(READ_TIMEOUT, budget.left("the agent's read")) if budget is not None else READ_TIMEOUT
    except LocalReadTimeout:
        raise Busy(f"the agent was not asked: {budget.why}") from None
    if req is None:
        raise Refused(f"no agent key is held for {ws}, so this server cannot reach its agent")
    req.add_header("X-Steering-Session", token)
    try:
        with _opener().open(req, timeout=wait) as r:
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


def read(params: dict, home: Path | None, budget: Budget) -> str:
    """The frames waiting for the thread or conversation the host names, read through its agent on
    its enrolment, each read held to what the call (`budget`) has left."""
    caller = caller_of(params)
    seen: list[Path] = []
    session = ""
    try:
        _, session, token = placed(caller, "frames", home, seen, budget)
        return render(ask_agent(seen[-1], session, token, caller.id, budget))
    except Refused as why:
        if seen:
            tell_agent(seen[-1], session, caller.id, f"{caller.host} frames refused: {why}", budget)
        raise


def run(argv: list[str], stdin: str | None, cwd: Path, budget: Budget | None = None) -> tuple[int, str, str]:
    """One client, in the thread's own directory, where it finds the workspace itself. Each names the
    session it speaks as in full, so it starts without the variables that say a process is some
    harness's session, or which project it serves: an app started from a Claude session's shell passes
    that session's on to this server, and a client carrying them would take the conversation for the
    shell's session, or look for its enrolment in the shell's project (#12730).

    It gets what the call (`budget`) has left, never a wait of its own: on a host slow enough a client's
    chain of reads outlasts any call, and the call then says so inside its bound (#13123)."""
    import subprocess
    from machine_harness import IDENTITY_ENV
    try:
        seconds = budget.left(f"{Path(argv[1]).name}") if budget is not None else tool_seconds() - CALL_MARGIN_S
    except LocalReadTimeout:
        # In its own words: a client that was not run took no time, whatever the budget's read says.
        raise Refused(f"{Path(argv[1]).name} was not run: {budget.why}") from None
    env = {k: v for k, v in os.environ.items() if k not in (*IDENTITY_ENV, "CLAUDE_PROJECT_DIR")}
    try:
        r = subprocess.run(argv, input=stdin or "", cwd=cwd, env=env, capture_output=True, text=True,
                           timeout=seconds)
    except subprocess.TimeoutExpired:
        raise Refused(f"{Path(argv[1]).name} did not answer within {seconds:.0f} s, and what it sent may "
                      "have landed: read the state it changes before calling again")
    except OSError as e:
        raise Refused(f"{Path(argv[1]).name} could not be run: {e}")
    return r.returncode, r.stdout, r.stderr


def resending(argv: list[str], stdin: str | None, cwd: Path, budget: Budget | None = None) -> tuple[int, str, str]:
    """A send whose answer was lost goes once more under the id the client printed, each run out of what
    the call has left."""
    r = run(argv, stdin, cwd, budget)
    m = re.search(r"resend with --retry=([A-Za-z0-9-]+)\s*$", r[1])
    return run([*argv, f"--retry={m.group(1)}"], stdin, cwd, budget) if m else r


def answered(r: tuple[int, str, str]) -> dict:
    code, out, err = r
    words = "\n".join(x for x in (out.strip(), err.strip()) if x) or f"the client exited {code} and said nothing"
    return {"content": [{"type": "text", "text": words}], **({} if code == 0 else {"isError": True})}


def tools_table() -> dict:
    known = table()
    if known is None:
        raise Refused("the plugin's typed tools' table could not be read")
    return known


def placed(caller: Caller, name: str, home: Path | None, seen: list[Path],
           budget: Budget | None = None) -> tuple[Path, str, str]:
    """The directory the caller's clients run in and its enrolled session and token; each workspace
    looked in is put in seen, and a refusal reaches the agent of the last one. Every lookup gets what
    the call (`budget`) has left."""
    if caller.host == "codex":
        rollout = rollout_of(caller.id, home or codex_home())
        if subagent(rollout):
            raise Refused(f"{name} is the session's own, never a subagent's")
        project = project_of(rollout)
        seen.append(workspace_of(project, budget))
        return project, *enrolment_of(seen[-1], caller.id)
    if caller.root and caller.root != caller.id:
        raise Refused(f"{name} is the session's own, never a subagent's")
    unplaced = []
    try:
        hub_wait = min(HUB_TIMEOUT, budget.left("the app's hub")) if budget is not None else HUB_TIMEOUT
    except LocalReadTimeout:
        raise Busy(f"the app's hub was not asked: {budget.why}") from None
    for folder in folders_of(caller.id, agy_root(), os.getppid(), hub_wait):
        try:
            seen.append(workspace_of(folder, budget))
        except Busy:
            raise
        except Refused as why:
            unplaced.append(str(why))
            continue
        if (mine := enrolled(seen[-1], caller.id)) is not None:
            return folder, *mine
    where = ", ".join(map(str, seen)) or "no workspace"
    raise Refused(f"no enrolment of conversation {caller.id} is stored in {where}"
                  + "".join(f"; {u}" for u in unplaced) + "; run connect.py in this conversation first")


def typed(name: str, args: dict, params: dict, home: Path | None, budget: Budget) -> dict:
    """A typed tool's call, made through its Python client on the calling thread's or conversation's
    enrolment. Every lookup and client gets what the call (`budget`) has left."""
    caller = caller_of(params)
    seen: list[Path] = []
    session = ""
    try:
        project, session, _ = placed(caller, name, home, seen, budget)
        table = tools_table()
        py = os.environ.get("STEERING_PYTHON") or sys.executable
        script = lambda client: str(ROOT / "steering" / "enroll" / client)  # noqa: E731
        if name == "checkpoint":
            return checkpointed(tools.checkpoint_call(table, args), py, script("checkpoint.py"), session, project, budget)
        if name in table["seat"]:
            call = tools.seat_call(table, name, args)
            if "refused" in call:
                raise Refused(call["refused"])
            speaker = ["--provider", caller.host, "--provider-session", caller.id]
            if call["client"] == "card":
                return answered(run([py, script("card.py"), "--lease", *speaker, *call["argv"]], None, project, budget))
            verb = ["say"] if call["client"] == "say" else ["post", "/steering/brain/reply"]
            return answered(resending([py, script("lease.py"), *speaker, *verb], call["stdin"], project, budget))
        call = tools.timer_call(table, name, args)
        if "refused" in call:
            raise Refused(call["refused"])
        argv = [py, script("timer.py"), session, *call["argv"]]
        return answered(resending(argv, call["stdin"], project, budget) if "stdin" in call else run(argv, None, project, budget))
    except Refused as why:
        if seen:
            tell_agent(seen[-1], session, caller.id, f"{caller.host} {name} refused: {why}", budget)
        raise


def checkpointed(call: dict, py: str, script: str, session: str, project: Path, budget: Budget) -> dict:
    """checkpoint.py: the text on stdin, and the lessons through a file of their own."""
    if "refused" in call:
        raise Refused(call["refused"])
    import tempfile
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
                                   *(["--card", call["card"]] if "card" in call else [])], call["text"], project, budget))
    finally:
        if learned:
            Path(learned).unlink(missing_ok=True)


def handle(method: str, params: dict, began: float | None = None) -> dict:
    """One request. A tool call's bound is counted from `began`, the moment the request was read, which
    a test may move; None is now."""
    if method == "initialize":
        return mcp_stdio.initialized(params, _version())
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": listed(table())}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        # The call's bound runs from the moment the request was read: each wait below is taken out of it.
        budget = call_budget(time.monotonic() if began is None else began)
        try:
            if name == "frames":
                return {"content": [{"type": "text", "text": read(params, None, budget)}]}
            known = table()
            if known is None or name != "checkpoint" and name not in known["seat"] and name not in known["timer"]:
                return {"content": [{"type": "text", "text": f"no tool {name}"}], "isError": True}
            if not isinstance(args, dict):
                raise Refused(f"{name}'s arguments are no object")
            return typed(name, args, params, None, budget)
        except Refused as why:
            print(f"2mw2lt {name}: refused: {why}", file=sys.stderr, flush=True)
            return {"content": [{"type": "text", "text": f"refused: {why}"}], "isError": True}
    raise ValueError(method)


def identity(root: Path) -> tuple[int, int] | None:
    """The directory at root, as the file system tells one from another, or None when it is gone."""
    try:
        st = root.stat()
    except OSError:
        return None
    return st.st_dev, st.st_ino


def watch(root: Path, started: tuple[int, int] | None, parent: int, wait: Callable[[float], bool],
          leave: Callable[[str], None], ppid: Callable[[], int] = os.getppid, interval: float = ORPHAN_POLL) -> None:
    """Every interval until wait says stop, leave once the directory at root is no longer the plugin
    directory this server was started from (started), or its parent, the hub, is gone."""
    while not wait(interval):
        now = identity(root)
        if now != started:
            return leave(f"its plugin directory {root} is {'gone' if now is None else 'another directory now'}")
        if ppid() != parent:
            return leave(f"the hub that started it ({parent}) is gone")


def main() -> int:
    global HOST
    HOST = "antigravity" if "--antigravity" in sys.argv[1:] else "codex"
    if HOST == "codex":
        mcp_stdio.serve(handle)
        return 0
    calling = threading.Lock()   # held through a call and its answer, so leaving never cuts one off

    def leave(why: str) -> None:
        try:
            try:
                print(f"2mw2lt frames: ending once no call is in flight, since {why}", file=sys.stderr, flush=True)
            except Exception:
                pass   # the app may have closed stderr; the server ends all the same
            calling.acquire()
        finally:
            os._exit(0)

    # The app starts the server in the plugin directory (RECORD 1-T7), so its working directory is
    # that directory as it was when the app started it, however soon it is replaced.
    named = os.environ.get("PLUGIN_ROOT")
    root = Path(named or ROOT)
    started = identity(Path(".") if named else root)
    threading.Thread(target=watch, args=(root, started, os.getppid(), threading.Event().wait, leave), daemon=True).start()
    mcp_stdio.serve(handle, busy=calling)
    return 0


if __name__ == "__main__":
    sys.exit(main())
