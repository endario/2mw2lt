#!/usr/bin/env python3
"""The zcode plugin's frames server (#6257): the one long-lived child a zcode session gives a
plugin, holding the session's steering stream and serving the `frames` tool.

It is the Claude module's counterpart in a harness with no module API: `hold.py --wake
plugin-frames` runs as this server's child and speaks the same one-line protocol; the holder
claim, the pending/read ledger and the ack-after-return rule are the module's, kept in
`steering-holders/` beside the claim (one holder location). The hold declares that lesser
capability: a wake into the session is typed as the frames pointer, never refused as one the
plugin answers itself (#7229). Two things the module does that no
zcode plugin can: submit a prompt to wake the session (no such channel exists — the hooks point
at event boundaries instead), and refuse a subagent's tool call (MCP carries no caller identity;
the pointer is only ever spoken to the session's own context, and the ack still follows the
frames reaching the model). Measured ground: `documentation/steering/plans/2026-10-13-zcode-seated-glue-design.md`.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable
from pathlib import Path

ROOT = Path(os.environ.get("ZCODE_PLUGIN_ROOT") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT / "steering"))
sys.path.insert(0, str(ROOT / "steering" / "enroll"))

import atomic_file  # noqa: E402
import holder  # noqa: E402
import mcp_stdio  # noqa: E402
import zcode_binding  # noqa: E402
from local_workspace import LOCAL_READ_SECONDS, LocalReadTimeout, client_seconds, workspace_root  # noqa: E402

KEEP_S = 2.0          # the keeper's cadence: the connect watch and the stopped check
SESSION_S = 30.0      # how often a held session is asked it is still the enrolled one
REFRESH_S = 60.0      # the module's claim refresh
WAIT_FIRST, WAIT_MAX = 1.0, 60.0   # the module's backoff for a hold that ended
READ_KEPT = 256       # ids of read frames kept to recognise a replay by
RECEIPT_TRIES = 3     # the module's: frames calls a receipt that did not arrive is sent again on
LOG_KEPT = 1 << 20    # the server's log is rotated past this many bytes, one old copy kept

TOOLS = [{
    "name": "frames",
    "description": "Read the steering frames waiting for this session, each with its "
                   "daemon-written from: line. Reading is the acknowledgement: what it returns "
                   "is acknowledged, so a frame that needs nothing gets no reply and no further call.",
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
}]


# What a frames call is given. ZCode bounds a tool call at 30 s where the plugin's manifest names no
# `timeoutMs` for its server (measured 2026-12-13 on zcode-4.1.2-52; .zcode-plugin/plugin.json names none,
# which client_read_chains_test.py reads back), and a reply that lands after it is dropped: the model never
# reads it, while this server would settle what it returned, acknowledging frames the session has not
# seen (#13123). So a client run inside a call gets what the call has left, less what the reply's own way
# back needs, and a read that outlasts it is refused in words, the frames still pending.
TOOL_SECONDS = 30.0
CALL_MARGIN_S = 5.0
CALL_SECONDS = TOOL_SECONDS - CALL_MARGIN_S
# What a client run after the reply is given — a receipt, the seat read — sized from the longest chain a
# client makes before it answers (client_read_chains_test.py counts it from the clients): lease.py's
# under zcode, its binding resolved three times over — each a walk of the process table from the client
# up through this server, which ran it, to the runtime, a `ps` read a hop on macOS, nine in all — with
# the door read from the workspace at each attempt. The settle runs inline, so the server answers no
# call while one is this slow.
CLIENT_SECONDS = client_seconds(lookups=9, walks=9, write=True)
# How soon after the server comes free a request must be read for it to have been waiting for that: the
# loop goes straight back to reading, so one already there is read in far less than this, and one that
# arrives later comes by at least a model's turn. Read later than this, a call waited for none of the
# last one's settling, however long that took.
QUEUED_GAP_S = 1.0
# How long after a settling ended a request read at once is still taken to have been queued behind it.
# A refusal re-arms the gap for the request read behind it, so a queue drains whole; this ends that,
# long after any queue of calls — one a call's bound — has drained, and soon enough that a model whose
# turns stayed under the gap (none measured) is refused a few times after a long settle, never for good.
QUEUE_DRAIN_S = 5.0


def _client(argv: list[str], stdin: str | None = None, timeout: float = CLIENT_SECONDS):
    """One steering client, run from the workspace the way the module runs them. On a busy host each of
    its reads may wait LOCAL_READ_SECONDS, so a client that runs once the reply is written — whose chain
    CLIENT_SECONDS covers — outlasts them all. The default is that chain, a receipt's or the seat read's;
    a client the keeper waits on names its own, shorter one."""
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, input=stdin)


def _version() -> str:
    try:
        named = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text()).get("version")
        return str(named) if isinstance(named, str) else ""
    except (OSError, ValueError):
        return ""


class Server:
    """Everything the session's glue owns: the binding, the claim, the hold child, the ledger."""

    def __init__(self, run=_client, now=time.time, spawn=None):
        self.run = run
        self.now = now
        # the hold child factory: argv -> (reader, lines); tests hand back a scripted child
        self._spawn = spawn or self._hold_child
        self.lock = threading.Lock()
        self.ws: Path | None = None          # the workspace of this session's cwd
        self.cwd: str | None = None          # the session's cwd, which its binding names
        self.psession: str | None = None     # the binding's session
        self.binding_error: str | None = None
        self.session = ""                    # the enrolment name, once connect mints one
        self.pending: list[str] = []
        self.inform: list[str] = []
        self.read: list[str] = []
        self.unsettled: list[tuple[list[str], int]] = []   # receipts that did not arrive, and tries
        self.unreported: list[str] = []      # what the last call's settling could not report
        self.child = None                    # the hold child running, for the stream to be held again
        self.taken: str | None = None        # the last frame the last read offered: said to the hold (#13367)
        self.owing: list[str] = []           # pending frames the recording lacks: hold the stream again for them
        self.asked: list[str] = []           # the frames asked for again already, each once
        self.hold_state: dict = {"state": "starting"}
        self.child_gen = 0
        self.stopping = threading.Event()
        self.first_start_began = threading.Event()   # keep_starting has taken up its first attempt
        self.first_start_done = threading.Event()    # that attempt concluded, however it ended
        self._last_claim = 0.0
        self._last_session_ask = 0.0
        self._last_connect_at: float | None = None
        # The last call's settling on the clock `handle` reads: how long it took after its reply, and
        # when it ended. The settle runs inline, so a call the runtime made while it did waited in the
        # pipe for up to as long again (#13123). What ran before the reply ran inside the call's own
        # bound, and is none of a later call's wait.
        self.settled_for = 0.0
        self.free_at = 0.0
        self.queued_until = 0.0    # when the last settling's queue is done, however slowly it drained

    # -- the ledger and the claim, one holder location -------------------------------

    def ledger_path(self) -> Path:
        return holder.claim_path(self.ws, self.psession).with_suffix(".ledger.json")

    def take_owed(self) -> list[str]:
        """What reads found pending and the recording lacks, taken by the keeper to be asked for,
        each once. Under the lock and whole: a read appends to what is owed (`frames`) under the
        same lock, so none lands between the taking and the clearing to be dropped there."""
        with self.lock:
            owed = self.owing
            self.asked += owed
            self.owing = []
        return owed

    def _write_ledger(self) -> None:
        path = self.ledger_path()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_file.write_atomic(path, json.dumps({
            "session": self.session, "pending": self.pending, "inform": self.inform,
            "read": self.read[-READ_KEPT:],
            "hold": self.hold_state, "at": self.now()}), mode=0o600)

    def claim(self) -> None:
        """The holder claim, as the module writes it: live while this server is, carrying its
        own account of the hold for `holder.state`/`holder.describe` to read."""
        path = holder.claim_path(self.ws, self.psession)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_file.write_atomic(path, json.dumps({
            "provider_session": self.psession, "module": _version(),
            "at": self.now(), "hold": self.hold_state}), mode=0o600)
        self._last_claim = self.now()

    def log_path(self) -> Path | None:
        if self.ws is None or self.psession is None:
            return None
        return holder.claim_path(self.ws, self.psession).with_suffix(".log")

    def log(self, text: str) -> None:
        """A line on stderr and in a file beside the claim, where a person can read it after the
        session ends (#7303)."""
        line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {text}\n"
        try:
            sys.stderr.write(line)
            sys.stderr.flush()
        except (OSError, ValueError):
            pass
        path = self.log_path()
        if path is None:
            return
        try:
            if path.stat().st_size > LOG_KEPT:
                os.replace(path, path.with_suffix(".log.1"))
        except OSError:
            pass
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with open(path, "a") as f:
                f.write(line)
        except OSError:
            pass

    def broke(self, where: str, exc: BaseException) -> str:
        """Log what raised in `where` with its traceback; the one-line cause, for the claim."""
        why = f"{where} broke: {type(exc).__name__}: {exc}"
        self.log(why + "\n" + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
        return why

    def enrolment_name(self) -> str:
        """`hold.py --session-of <psession>`: the enrolment name connect minted, or ''."""
        # One lookup's chain, not a settle's: the keeper refreshes the claim between its turns, and a
        # child waited on for longer than holder.FRESH_S would let the claim go stale.
        asked = self.run(["python3", str(ROOT / "steering/enroll/hold.py"), "--session-of",
                          self.psession], timeout=client_seconds(1))
        if asked.returncode != 0:
            # The client answers success with nothing for a session with no enrolment; anything else is a read
            # that did not answer (a busy host's workspace lookup, say), which '' would read as the enrolment
            # gone. It raises to the keeper's own retry, with the client's words in the log.
            raise subprocess.SubprocessError(f"the enrolment lookup did not answer (exit {asked.returncode}): "
                                             f"{(asked.stderr or '').strip()[:300] or 'no reason given'}")
        return asked.stdout.strip()

    # -- the hold child ---------------------------------------------------------------

    def _hold_child(self, argv: list[str]):
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, cwd=self.cwd)
        # The child says why it holds, rebinds or ends only on stderr: kept in this server's log,
        # an ended hold names its cause rather than an exit code alone.
        threading.Thread(target=self._log_child, args=(proc,), daemon=True,
                         name=f"hold stderr {proc.pid}").start()
        return proc, lambda: iter(lambda: proc.stdout.readline(), "")

    def _log_child(self, proc) -> None:
        for line in iter(proc.stderr.readline, ""):
            self.log(f"hold {proc.pid}: {line.rstrip()}")

    def start_hold(self, gen: int) -> None:
        argv = ["python3", str(ROOT / "steering/enroll/hold.py"), "--wake", "plugin-frames",
                "--provider", "zcode", "--provider-session", self.psession]
        proc = None
        try:
            # the reader of the hold this one replaces may still be noting its end
            with self.lock:
                self.hold_state = {"state": "starting"}
                self.claim()
                self._write_ledger()
            proc, lines = self._spawn(argv)
            self.child = proc
            threading.Thread(target=self._read_hold, args=(proc, lines, gen), daemon=True,
                             name=f"hold reader {gen}").start()
        except Exception as e:
            # a start that raised is retried on the keeper's backoff, never left `starting`
            # with a child nobody reads or none at all
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass
            self._note({"state": "retrying", "attempt": 1,
                        "refusal": self.broke("the hold's start", e)})

    def end_hold(self) -> None:
        """End the hold child running, for the keeper to start another: a new hold is handed again
        every frame still unsettled (#13367)."""
        proc, self.child = self.child, None
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass

    def _read_hold(self, proc, lines, gen: int) -> None:
        """Follow the child; a reader that raises ends it, so the keeper holds the stream again
        rather than leaving a child nobody reads."""
        try:
            self._follow(proc, lines, gen)
        except Exception as e:
            why = self.broke("the hold reader", e)
            if gen != self.child_gen or self.stopping.is_set():
                return
            try:
                proc.kill()
            except Exception:
                pass
            self._note({"state": "retrying", "refusal": why})

    def _follow(self, proc, lines, gen: int) -> None:
        for line in lines():
            if gen != self.child_gen or self.stopping.is_set():
                break
            try:
                noted = json.loads(line)
            except ValueError:
                continue
            if not isinstance(noted, dict) or not isinstance(noted.get("kind"), str):
                continue
            kind = noted["kind"]
            if kind == "held":
                self._note({"state": "holding", "hold": noted.get("hold"), "since": self.now()})
            elif kind == "refused":
                retry = bool(noted.get("retry"))
                self._note({"state": "retrying" if retry else "stopped",
                           "refusal": noted.get("why"),
                           **({} if retry else {"remedy": noted.get("remedy")
                                                 or "run /skill 2mw2lt:connect"})})
                if not retry:
                    return
            elif kind == "seat":
                self._seat_generation(noted)
            elif noted.get("wakes"):
                self._frame(noted)
        if gen != self.child_gen or self.stopping.is_set():
            return
        # a stream that ended is held again: the module reopens every transport failure
        self._note({"state": "retrying", "refusal": f"the hold ended ({proc.poll()})"})

    def _note(self, hold: dict) -> None:
        """The keeper acts on the state in memory, so a claim or ledger that cannot be written
        is logged, never the end of the thread that noted it."""
        self.log(f"hold {hold.get('state')}: {json.dumps({k: v for k, v in hold.items() if k != 'state'})}")
        with self.lock:
            self.hold_state = hold
            try:
                self.claim()
                self._write_ledger()
            except Exception as e:
                self.broke("writing the claim", e)

    def _seat_generation(self, noted: dict) -> None:
        with self.lock:
            if isinstance(noted.get("id"), str) and isinstance(noted.get("generation"), int):
                self.read.append(noted["id"])
                self._write_ledger()

    def _frame(self, noted: dict) -> None:
        """An unread frame joins the pending set (the module's `owed`); informs remain there
        without earning a pointer from the hooks."""
        fid = noted.get("id")
        with self.lock:
            if isinstance(fid, str) and fid not in self.pending and fid not in self.read:
                self.pending.append(fid)
                if noted.get("inform") is True:
                    self.inform.append(fid)
                self._write_ledger()

    # -- the keeper: claim refresh, connect watch, hold lifecycle ---------------------

    def keeper(self) -> None:
        """The module's timing, as a poll: hold the claim, start the hold once connect mints a
        session, end it when the session is gone, retry the curable ends on the module's
        backoff. A stopped hold is held again only by a later connect, the remedy it names.

        Nothing but stopping ends it (#7303): it alone holds the stream again, so a turn that
        raises is logged with its cause and the next turn runs. A lookup that raised is no
        answer, so a held session is not stopped by one."""
        wait = WAIT_FIRST
        while not self.stopping.is_set():
            try:
                wait = self._keep(wait)
            except Exception as e:
                self.broke("the keeper", e)
                self.stopping.wait(KEEP_S)

    def _keep(self, wait: float) -> float:
        """One turn of the keeper, its own wait included; the backoff the next turn starts from."""
        now = self.now()
        if now - self._last_claim >= REFRESH_S:
            try:
                with self.lock:
                    self.claim()
            except OSError:
                pass
        state = self.hold_state.get("state")
        if state == "stopped" and holder.connected_at(self.ws, self.psession) in (None, self._last_connect_at):
            self.stopping.wait(KEEP_S)
            return wait
        if state == "stopped" or not self.session:
            # the connect record changes without a subprocess: connect.py writes it the
            # moment it binds, and only then is a name worth asking for. A record that
            # never lands (a connect from before this server started, on a machine whose
            # holder directory was not there to take it) is still asked for, at the
            # session cadence, so the hold is late rather than never. An ask that raised
            # leaves the record unspent, to be asked for again next turn.
            at = holder.connected_at(self.ws, self.psession)
            fresh_record = at is not None and at != self._last_connect_at
            if fresh_record or (at is None and now - self._last_session_ask >= SESSION_S):
                self._last_session_ask = now
                named = self.enrolment_name()
                if fresh_record:
                    self._last_connect_at = at
                if named:
                    with self.lock:
                        if named != self.session:
                            self.pending, self.inform, self.read = [], [], []
                        self.session = named
                    self.child_gen += 1
                    self.start_hold(self.child_gen)
                    wait = WAIT_FIRST
            self.stopping.wait(KEEP_S)
            return wait
        if self.owing and state == "holding":
            # Frames the ledger holds pending and the recording does not (#13367): the door writes a
            # frame to a hold once and hands every unsettled one to each new hold, so the stream is
            # held again for them, each asked for once.
            self.take_owed()
            self.child_gen += 1
            self.end_hold()
            self.start_hold(self.child_gen)
            self.stopping.wait(KEEP_S)
            return WAIT_FIRST
        if state == "retrying":
            self.child_gen += 1
            self.start_hold(self.child_gen)
            wait = min(wait * 2, WAIT_MAX)
            self.stopping.wait(wait)
            return wait
        if now - self._last_session_ask >= SESSION_S:
            self._last_session_ask = now
            if self.enrolment_name() == "":
                with self.lock:
                    self.session = ""
                    self.pending, self.inform, self.read = [], [], []
                    self.child_gen += 1        # ends the reader; its lines stop counting
                    self.hold_state = {"state": "stopped", "refusal": "this session "
                                            "disconnected", "remedy": "run /skill 2mw2lt:connect"}
                    self.claim()
                    self._write_ledger()
                return wait
        self.stopping.wait(KEEP_S)
        return wait

    # -- the frames tool ---------------------------------------------------------------

    def frames(self, seconds: float = CLIENT_SECONDS,
               clock: Callable[[], float] = time.monotonic) -> tuple[str, Callable[[], None] | None]:
        """The module's `tool.call` for frames: the pending frames' text, and what settles them
        once that text has been written back: their envelopes acked, their says receipted
        (#7136), the seat read posted. A receipt that does not arrive withholds nothing: the
        receipt is sent again on the next call (#7396), and that call says what was not
        reported. `seconds` is what the recording's read may take: a call passes what it has left,
        and every client the read runs before its reply shares that one bound."""
        deadline = clock() + seconds
        with self.lock:
            pending, session, owing = list(self.pending), self.session, list(self.unsettled)
            told, self.unreported = self.unreported, []
        said = f"(not reported after the last frames call: {'; '.join(told)})\n\n" if told else ""
        if not session or not (pending or owing):
            return said + "No steering frame is waiting.", None
        if seconds <= 0:
            # Refused before it began: a read started now would be cut by the runtime, its reply dropped.
            self.log("frames: refused: this call had no time left to read the recording with")
            return said + "The waiting frames could not be read (this call had no time left); call frames again.", None
        try:
            asked = self.run(["python3", str(ROOT / "steering/enroll/hold.py"), "--frame-path", session,
                             *([self.taken] if self.taken else [])], timeout=seconds)
        except subprocess.TimeoutExpired:
            # Cut here, inside the call, rather than by the runtime after it: the frames stay pending, as
            # nothing was read.
            self.log(f"frames: refused: hold.py --frame-path did not finish in the {seconds:.0f} s this call had left")
            return said + (f"The waiting frames could not be read (hold.py --frame-path did not finish in the "
                           f"{seconds:.0f} s this call had left); call frames again."), None
        except (subprocess.SubprocessError, OSError) as e:
            # The frames stay pending: nothing was read, so nothing is acknowledged.
            return said + f"The waiting frames could not be read ({type(e).__name__}); call frames again.", None
        if asked.returncode != 0:
            # The client's refusal is an unanswered read, never "no frame is waiting": the frames stay pending.
            why = (asked.stderr or "").strip()[:300] or f"exit {asked.returncode}"
            return said + f"The waiting frames could not be read ({why}); call frames again.", None
        recording = ""
        try:
            recording = Path(asked.stdout.strip()).read_text()
        except FileNotFoundError:
            # No record: the hold has written none. Every pending frame is then one the recording
            # lacks, said and asked for again below (#13367), and the new hold opens the record.
            pass
        except (OSError, ValueError) as e:
            # Unreadable is not empty (#13367): nothing was read, so nothing is taken as offered,
            # asked for again or acknowledged, and the frames stay pending. A record that is not
            # text (`UnicodeDecodeError`, a ValueError) is one no frame can be read from.
            self.log(f"frames: refused: the recording could not be read: {type(e).__name__}")
            return said + (f"The waiting frames could not be read (the recording: {type(e).__name__}); "
                           "call frames again."), None
        text, envelopes, says, found, directives, generation = _pick(recording, pending)
        fresh = [["ack.py", session, ulid] for ulid in envelopes] + \
            [["hold.py", "--read-say", session, sid] for sid in says]
        with self.lock:
            self.pending = [i for i in self.pending if i not in found]
            self.inform = [i for i in self.inform if i not in found]
            self.read = (self.read + found)[-READ_KEPT:]
            # What this read offered through: the last frame it returned, said to the hold so
            # its trim keeps what came after it that the reader can be owed (#13367). Never the
            # record's last line: a frame recorded after the ledger was taken above is in the
            # record and not yet pending, so it was not offered, and a read that returned none
            # says nothing.
            if found:
                self.taken = found[-1]
            self._write_ledger()
            # Read with the ledger, under the same lock the keeper takes what is owed under
            # (`take_owed`): the two lists are this thread's and the keeper's alike.
            asked = list(self.asked)
        unasked, asked_before = _lacking([i for i in pending if i not in found], asked)
        # The word is said before the stream is held again, and not only with the next read's
        # client (`--took-through`, which answers whether the hold was told; a lookup that carried
        # the word says nothing of that): the frames about to be handed to a new hold must land
        # after it to be kept, and a burst before the next read would trim them by age as it did the
        # first time. A read that returned no frame vouches for no line, and tells the empty word:
        # every line it can be owed is kept. Once a frame has been asked for, every read that
        # returns says its word at once. It has what the call has left, the same bound as the
        # read's own client: a reply is never late for it.
        told = True
        before_ask, said_before = bool(unasked), bool(asked and self.taken)
        if before_ask or said_before:
            left = deadline - clock()
            outcome = "this call had no time left"
            if left > 0:
                try:
                    done = self.run(["python3", str(ROOT / "steering/enroll/hold.py"), "--took-through",
                                     session, *([self.taken] if self.taken else [])], timeout=left)
                    outcome = "said" if done.returncode == 0 else f"it exited {done.returncode}"
                except subprocess.TimeoutExpired:
                    outcome = f"hold.py --took-through did not finish in the {left:.0f} s this call had left"
                except (subprocess.SubprocessError, OSError) as e:
                    outcome = type(e).__name__
            if outcome != "said":
                self.log(f"frames: the word for the record was not said: {outcome}")
            told = outcome == "said"
        # Frames are handed again after the word, or not yet. The stream is held again only once
        # the word is told: a word this call could not say, for want of time or of a client that
        # answered, stays in memory for the next read's client to carry, and a call that has said
        # it asks.
        held = told or not unasked
        if unasked and held:
            with self.lock:
                self.owing += [i for i in unasked if i not in self.owing and i not in self.asked]
            self.log(f"frames: {len(unasked)} pending frame(s) the recording does not hold; the stream "
                     "is held again so what is still unsettled is sent again")
        elif unasked:
            self.log(f"frames: {len(unasked)} pending frame(s) the recording does not hold; the stream "
                     "is held again once the word is said, on a call that says it")

        def attempt(argv: list[str], stdin: str | None = None):
            """The client's answer, or why it gave none: a settle that raised would settle nothing."""
            try:
                return self.run(argv, stdin=stdin), ""
            except (subprocess.SubprocessError, OSError) as e:
                return None, f"did not finish ({type(e).__name__})"

        def settle() -> None:
            failures, unsettled = [], []
            for argv, tries in [o for o in owing if o[0] not in fresh] + [(f, 0) for f in fresh]:
                done, why = attempt(["python3", str(ROOT / "steering/enroll" / argv[0]), *argv[1:]])
                if done is None or done.returncode != 0:
                    again = tries + 1 < RECEIPT_TRIES
                    failures.append(f"{' '.join([argv[0], *argv[1:-2], argv[-1]])} "
                                    f"{why or f'exited {done.returncode}'}"
                                    + (", sent again on this call" if again else ", not sent again"))
                    if again:
                        unsettled.append((argv, tries + 1))
            if directives or generation is not None:
                body = json.dumps({"directives": directives,
                                   **({"seat_generation": generation} if generation is not None
                                      else {})})
                posted, why = attempt(["python3", str(ROOT / "steering/enroll/lease.py"),
                                       "--provider", "zcode", "--provider-session", self.psession,
                                       "post", "/steering/seat/read"], stdin=body)
                if posted is None or posted.returncode != 0:
                    failures.append(f"the foreground seat read was refused: "
                                    f"{why or posted.stdout.strip() or posted.stderr.strip()}")
            for failure in failures:
                self.log(f"frames: {failure}")
            with self.lock:
                self.unsettled = unsettled
                self.unreported += failures

        answer = said + text
        if untold := _unrecorded((unasked, asked_before), held):
            answer += ("\n" if text else "") + untold
        elif not text:
            answer += "No steering frame is waiting."
        return answer, settle

    # -- lifecycle ---------------------------------------------------------------------

    def start(self) -> bool:
        """Resolve the binding and claim; False when this process serves no zcode session —
        which it still answers, saying why, so the model is never left with a silent tool."""
        try:
            self.ws = workspace_root(Path.cwd(), timeout=LOCAL_READ_SECONDS)
        except LocalReadTimeout as why:
            # A busy machine is not a directory outside every workspace: say which read waited.
            self.binding_error = f"{why}; the tool answers once the machine does"
            return False
        except Exception:
            self.binding_error = "this directory is no steering workspace"
            return False
        try:
            self.cwd = os.getcwd()
            binding = zcode_binding.resolve(self.ws, cwd=self.cwd)
        except zcode_binding.Refused as why:
            self.binding_error = str(why)
            return False
        self.psession = binding["psession"]
        self.claim()
        threading.Thread(target=self.keeper, daemon=True, name="keeper").start()
        return True


def _pick(recording: str, pending: list[str]):
    """The recording's pending frames: their text, envelope ulids, the ids of the says to
    receipt, found ids, the directives and seat generation the seat read carries.

    The twin of the module's `frames.ts pick` — the same recording fixtures fail both. The
    recording holds `data: {json}` lines, every frame carrying the daemon's `id`; an envelope
    contributes its ulid, a say the id its receipt settles (#7136), a seat its generation."""
    want = set(pending)
    out, envelopes, says, found, directives = [], [], [], [], []
    generation = None
    for raw in recording.splitlines():
        if not raw.startswith("data: "):
            continue
        try:
            frame = json.loads(raw[6:])
        except ValueError:
            continue
        if not isinstance(frame, dict) or frame.get("id") not in want:
            continue
        want.discard(frame.get("id"))
        found.append(frame["id"])
        out.append(raw[6:])
        if frame.get("kind") == "envelope" and isinstance(frame.get("ulid"), str):
            envelopes.append(frame["ulid"])
            directives.append(frame["ulid"])
        elif frame.get("kind") == "say" and isinstance(frame.get("directive"), str):
            # A seat relay of a member's request carries its own directive id and stays the seat
            # read's, as it always was.
            directives.append(frame["directive"])
        elif frame.get("kind") == "say":
            # A plain say settles under its frame id, which is its directive row's, when this tool
            # returns it (#7136).
            says.append(frame["id"])
        elif frame.get("kind") == "seat":
            value = frame.get("generation")
            if (isinstance(value, (int, float)) and not isinstance(value, bool)
                    and abs(value) <= 9007199254740991 and value == int(value)):
                generation = int(value)
    return "\n".join(out), envelopes, says, found, directives, generation


def _lacking(missing: list[str], asked: list[str]) -> tuple[list[str], list[str]]:
    """Of the pending frames the recording does not hold, those not yet asked for again and those
    that were (#13367)."""
    return [i for i in missing if i not in asked], [i for i in missing if i in asked]


def _unrecorded(lacking: tuple[list[str], list[str]], held: bool = True) -> str:
    """What the tool says of pending frames its recording lacks, rather than that nothing waits: the
    ledger and the recording disagree, and the session is woken for what it cannot be shown. `held`
    is whether this call holds the stream again for them."""
    fresh, stale = lacking
    out = []
    if fresh:
        out.append(f"{len(fresh)} frame{'s' if len(fresh) > 1 else ''} this plugin holds pending "
                   f"{'are' if len(fresh) > 1 else 'is'} not in its recording ({', '.join(fresh)}): "
                   "the ledger and the recording disagree. "
                   + ("The stream is held again, so that what is still unsettled is sent again: call "
                      "frames again." if held else
                      "This call could not say where it took the record, so the stream is not held again "
                      f"yet: call frames again, and that call holds {'it' if len(fresh) == 1 else 'them'} again."))
    if stale:
        them = "them" if len(stale) > 1 else "it"
        out.append(f"Still not in its recording after being asked for again ({', '.join(stale)}): the new hold "
                   f"may not have been handed {them} yet, and nothing here can show {them}.")
    return "\n".join(out)


def handle(method: str, params: dict, server: Server, clock: Callable[[], float] = time.monotonic) -> dict | mcp_stdio.Reply:
    began = clock()   # the call's bound runs from here: every wait below is taken out of it
    if method == "initialize":
        return mcp_stdio.initialized(params, _version())
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        if params.get("name") != "frames":
            return {"content": [{"type": "text", "text": f"no tool {params.get('name')}"}],
                    "isError": True}
        if server.psession is None:
            # A call can outrun the first start — the runtime starts this server with the
            # session, before any hook has published the binding, and a per-call server loses
            # that race on every call (#9559) — so wait for that one attempt within a bound
            # rather than refusing it outright, and let the refusal below name what the start
            # found, never a bare None (#9470). The first wait spans the thread-start window
            # too; what never began never concludes, so only a begun attempt is waited on.
            if server.first_start_began.wait(START_BEGAN_WAIT_S):
                server.first_start_done.wait(FIRST_START_WAIT_S)
        if server.psession is None:
            why = server.binding_error
            if why is None and server.first_start_began.is_set():
                why = ("the binding had not resolved yet: the first start was still running; "
                       "call frames again, and restart the session if it keeps refusing")
            elif why is None:
                why = ("the binding was never resolved: this server never began its start, as a "
                       "session's own always does — call frames again, and restart the session "
                       "if it keeps refusing")
            return {"content": [{"type": "text", "text": f"refused: this plugin serves no "
                                                        f"zcode session here: {why}"}]}
        # A request read the moment the server came free may have been waiting behind the last call's
        # settling, for up to as long as that took, and the runtime counted that against this call's
        # bound already. Nothing is read where no read could land inside what is left; otherwise the
        # read gets that. A call with nothing to settle leaves none of this to the next one.
        #
        # A refusal spends none of the wait: the runtime sends the next call as soon as it drops a
        # reply, so the requests read behind a refusal were queued behind the same settling, each as
        # spent as the one before, and each is refused too — the gap is measured again from each
        # refusal, so a queue drains whole, until QUEUE_DRAIN_S has passed since the settling ended.
        # Only a call that reads, or that comes after the gap, spends it.
        queued = began < server.queued_until and began - server.free_at < QUEUED_GAP_S
        waited = server.settled_for if queued else 0.0
        if waited >= CALL_SECONDS:
            why = (f"this call may have waited behind the last one's receipts, which took {waited:.0f} s, "
                   "longer than the runtime keeps a call open")
            server.log(f"frames: refused unread: {why}")
            server.free_at = clock()
            return {"content": [{"type": "text", "text": f"The waiting frames could not be read ({why}); "
                                                        "call frames again."}]}
        server.settled_for = 0.0
        text, settle = server.frames(seconds=CALL_SECONDS - waited - (clock() - began), clock=clock)
        server.free_at = clock()      # free until a settle runs, and then once it has

        def settled() -> None:
            replied = server.free_at
            try:
                settle()
            finally:
                server.settled_for = clock() - replied
                server.free_at = clock()
                server.queued_until = server.free_at + QUEUE_DRAIN_S

        return mcp_stdio.Reply({"content": [{"type": "text", "text": text}]}, then=settled if settle else None)
    raise ValueError(method)


# How often a server that found no binding at its start looks again. The runtime starts the
# plugin's MCP server with the session, before any hook has published the binding (measured live,
# M4 2026-10-14: the first frames call refused "the binding … is unreadable"), so the start is
# retried until a hook has run.
RETRY_S = 3.0

# How long a frames call first waits for keep_starting to take up the first attempt: main()
# starts that thread before it serves stdin, so this spans a loaded machine's thread start, and
# only a server built without the thread (a hand-built one, in a test) waits it out (#9559).
START_BEGAN_WAIT_S = 1.0

# How long a frames call waits for that first start to conclude before refusing (#9559): the
# first wait for a frames call. A start on a busy machine may outlast it (the ancestry walk's `ps` calls and the
# workspace probe each wait up to LOCAL_READ_SECONDS), and the call then refuses saying the first start was
# still running; the keeper goes on, and the next call finds the binding.
FIRST_START_WAIT_S = 10.0


def keep_starting(server: Server) -> None:
    """Start the server, retrying until a binding resolves or the session ends. A start that
    raises (an unreadable binding, a claim it cannot write) is retried like one that refused.
    The first attempt is marked done however it ends, so a frames call that arrived during it
    waits for it instead of refusing the race (#9559)."""
    server.first_start_began.set()
    while True:
        try:
            if server.start():
                return
        except Exception as why:
            server.binding_error = f"the binding could not be read or claimed: {why}"
            server.broke("the start", why)
        finally:
            server.first_start_done.set()
        if server.stopping.wait(RETRY_S):
            return


def main() -> int:
    server = Server()
    # every thread here is the server's: one that ends on an exception says so, with its cause
    threading.excepthook = lambda died: server.broke(
        f"the {died.thread.name if died.thread else 'unnamed'} thread", died.exc_value)
    threading.Thread(target=keep_starting, args=(server,), daemon=True, name="start").start()
    mcp_stdio.serve(lambda method, params: handle(method, params, server))
    server.stopping.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
