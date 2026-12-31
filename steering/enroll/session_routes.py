"""The session commands on Go (C5, documentation/architecture/go-c5-session-client-design.md).

The machine observes and enrols on its own carrier. Session requests present their bearer with this
machine's credential.
"""
from __future__ import annotations

import contextlib
import email.utils
import fcntl
import hashlib
import http.client
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

sleep = time.sleep

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import atomic_file  # noqa: E402
import card_grammar  # noqa: E402
import door  # noqa: E402
import refusal  # noqa: E402
import requestlog  # noqa: E402

MACHINE_CARRIER = "X-Steering-Agent-Credential"
SESSION_CARRIER = "X-Steering-Session-Credential"
# A refusal of an invalid token: unknown or expired, which Go answers alike; one whose epoch was
# ended (retired, left, swept, or enrolled again elsewhere); or a stored token not shaped as one,
# which can never act. Each is repaired by connecting again.
INVALID_TOKEN = frozenset({"session-token-locator-read", "session-credential-ended", "session-credential-carrier-shape"})
# How long, and how many times, a throttled or unavailable answer is sent again: past either the
# refusal is reported rather than held, whatever wait Go asked for.
RETRY_LIMIT = 30.0
RETRY_ATTEMPTS = 5
# How long one attempt of a write waits for its answer. With the resends before it, this is what a client's
# chain ends with (local_workspace.client_seconds), which client_read_chains_test.py reads back.
WRITE_TIMEOUT = 10.0
# What the gateway answers when the silo behind it does not (`door.py` answers the same shape):
# the request itself is not refused, the wire is down, so it is resent like a lost answer. A 503
# that carries a `Retry-After` — one this client can read or not — is Go pacing the request, not
# the wire: an unreadable wait is reported at once, exactly as a readable one is waited.
GATEWAY_DOWN = frozenset({502, 503, 504})


class Refused(Exception):
    """Go refused the request. `code`, `field` and `remedy` are its problem's. The reason Go named,
    `detail`, rides the message after the request id, so every reader that prints the exception
    says why, not only the code and ids (#9022). `title` is the sentence the server's refusal
    catalogue carries (doc 206): when it arrives, the message leads with the server's words —
    what was refused and what would succeed — and the code rides in brackets, so matchers and
    greps still find it. A client composes no remedy of its own for a refusal that carries one."""

    def __init__(self, status: int, code: str, field: str = "", wait: int | None = None, request: str = "",
                 remedy: str = "", detail: str = "", title: str = "", relay: bool = False):
        super().__init__(f"refused ({status}): " + (title or code)
                         + (f" [{code}]" if title and code != title else "")
                         + (f" [{field}]" if field else "")
                         + (f" request {request}" if request else "")
                         + (f": {detail}" if detail else ""))
        self.status, self.code, self.field, self.wait, self.request = status, code, field, wait, request
        self.remedy = remedy
        # What Go's refusal names beyond its code, where it names one: a commission's id.
        self.detail = detail
        # The server's sentence, where its catalogue carries one (doc 206); empty when it does not.
        self.title = title
        # The agent's relay refused it before the door (#10265), in its own words and with no code.
        self.relay = relay


def reconnect(e: Refused, reason: str | None = None, session: str = "") -> str:
    """A refusal connecting again repairs, unless nothing the session sends can (`unrepairable`)."""
    return unrepairable(e, session) or refusal.reconnect(reason or str(e))


def outdated(e: Refused) -> str | None:
    """The refusal to give when Go named this client older than its contract, which no resend or
    reconnect repairs; None otherwise."""
    return refusal.outdated(str(e)) if e.remedy == "update-plugin" else None


def unrepairable(e: Refused, session: str = "") -> str | None:
    """The refusal to give when nothing this session sends can repair it; None otherwise. Go named
    this client older than its contract, or the agent's relay settled a refusal before the door
    (#10265): every line a sandboxed launch sends, connect's included, rides the bearer the relay
    refused, so only the brain, relaunching the session, can act on the relay's own cause (#10457)."""
    if e.relay and settled(e):
        return refusal.refuse(f"{e}: its agent's relay refused it before the door, and every line this session sends rides the same bearer",
                              hand_to=("the brain", f"blocked: {session or 'this session'} on its agent's relay refusing its bearer"))
    return outdated(e)


def gateway_down(status: int, paced: str, problem: dict) -> bool:
    """Whether an answer is the wire's, to be sent again: a gateway's, and never Go's own 503, one
    that paces the request (`paced`, its Retry-After) or says a state that stands (remedy `none`)."""
    if status == 503 and (paced or _remedy(problem) == "none"):
        return False
    return status in GATEWAY_DOWN


def _remedy(problem: dict) -> str:
    got = problem.get("remedy")
    return got if isinstance(got, str) else ""


class Unsent(OSError):
    """No answer came: the request may or may not have been committed."""


def _base() -> str:
    """The workspace's routes: the door, which on Go names its workspace (`/<team>/<workspace>`);
    for a sandboxed launch's session, its agent's relay, which sends them on (#10265)."""
    if door.launch_bearer():
        return f"{door.relay_base()}/api/v1"
    base, _ = door.door()
    _, workspace = door.split(base)
    if not workspace:
        raise SystemExit(f"STEERING_DOOR {base}: a Go workspace's door names it (…/<team>/<workspace>)")
    return f"{base}/api/v1"


def _machine_token() -> str:
    if door.launch_bearer():
        raise SystemExit("this session is a sandboxed launch's, which holds no machine credential: its agent "
                         "enrolled it and relays its own session's requests, and nothing else is sent from it")
    import credential  # noqa: E402
    token = credential.for_url(door.door()[0])
    if not token:
        raise SystemExit("this OS user holds no machine credential for this door: run /2mw2lt:install")
    return token


def session_headers(token: str) -> dict[str, str]:
    """The paired credentials for one direct session request."""
    bearer = door.launch_bearer()
    if bearer:
        # The agent adds the machine's credential, to this session's own requests alone.
        return {SESSION_CARRIER: token, "Authorization": f"Bearer {bearer}", "User-Agent": door.USER_AGENT}
    # A relay sends to its agent's own door whatever is named here; the direct carrier would
    # send this token wherever STEERING_DOOR points.
    door.recorded_override()
    return {SESSION_CARRIER: token, MACHINE_CARRIER: _machine_token(), "User-Agent": door.USER_AGENT}


def _renewed(e: urllib.error.HTTPError, problem: dict, presented: str | None) -> bool:
    """Whether the machine credential a request presented was superseded by its renewal between
    the read and the send. Go refuses it before any effect, so the request goes once more on the
    renewed one (measured 2026-10-13: a gate carry 100 ms after a renewal)."""
    if e.code != 403 or problem.get("code") != "binding-lifecycle-mismatch" or not presented:
        return False
    import credential  # noqa: E402
    try:
        return _machine_token() != presented
    except (SystemExit, credential.NoCredential):
        return False


def _refused(e: urllib.error.HTTPError, problem: dict) -> "Refused":
    """The refusal `e` answered, with the reason it gave: Go's detail, or the agent's relay's own
    words when it refused before the door (#10265), so a caller can tell what to fix."""
    wait_seconds = problem.get("wait_seconds")
    detail = problem.get("detail")
    relay = not problem.get("code") and isinstance(problem.get("refused"), str)
    if not isinstance(detail, str) and isinstance(problem.get("refused"), str):
        detail = problem["refused"]
    title = problem.get("title")
    return Refused(e.code, problem.get("code") or "unexplained", problem.get("field") or "",
                   wait_seconds if isinstance(wait_seconds, int) else None, _request(e, problem), _remedy(problem),
                   (detail if len(detail) <= 200 else detail[:199] + "…") if isinstance(detail, str) else "",
                   title if isinstance(title, str) else "", relay)


def post(path: str, body: dict, key: str, carrier: str, token: str, timeout: float = WRITE_TIMEOUT,
         resend: bool = True, method: str = "POST", utf8: bool = False, raw: bytes | None = None,
         extra: dict[str, str] | None = None) -> dict:
    """One write under `key`, sent again under the same key while Go asks it to wait, and again
    when the wire loses the answer — no answer, a reset, a gateway speaking for a silo that is
    down, an answer that is not JSON, as a captive portal's is — within one budget the call owns,
    each resend one line of progress on stderr (#5974). `resend=False` names a write Go records
    nothing to replay a resend under the key (a mint), which keeps one attempt however its
    answer is lost. `method` names the verb where a route's is not POST, as the bulletin's post
    is a PUT. `utf8` sends the body's text as UTF-8 rather than escaped to ASCII, so a quotation
    the door's body bound admits is not refused for its escapes. `raw` is sent as the body in
    `body`'s place, for a route that takes a file's own bytes, with its headers in `extra`."""
    data = json.dumps(body, ensure_ascii=not utf8).encode() if raw is None else raw
    started, attempts = time.monotonic(), 0
    again = door.resender(started, f"session: {path}", resend=resend)
    renewed = False
    while True:
        headers = (session_headers(token) if carrier == SESSION_CARRIER
                   else {carrier: token, "User-Agent": door.USER_AGENT})
        headers.update({"Content-Type": "application/json", "Idempotency-Key": key, **(extra or {})})
        req = urllib.request.Request(_base() + path, data=data, method=method, headers=headers)
        try:
            with door.open_direct(req, timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            problem = _problem(e)
            if not renewed and carrier == SESSION_CARRIER and _renewed(e, problem, req.get_header(MACHINE_CARRIER.capitalize())):
                renewed = True
                continue
            paced = (e.headers.get("Retry-After") or "").strip() if e.headers else ""
            pause = _retry_after(e) if e.code in (429, 503) and paced else None
            if pause is None:
                if gateway_down(e.code, paced, problem) \
                        and (wait := again(f"the gateway answered {e.code}")) is not None:
                    sleep(wait)
                    continue
            else:
                # A wait Go named is waited out under the attempts this call owns: the pacing and
                # the wire share one budget from the call's start, and a gateway resend spends
                # none of the pacing's attempts.
                attempts += 1
                if attempts < RETRY_ATTEMPTS and time.monotonic() - started + pause <= RETRY_LIMIT:
                    sleep(pause)
                    continue
            raise _refused(e, problem) from None
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException, ValueError) as e:
            if (wait := again(f"no answer ({e})")) is not None:
                sleep(wait)
                continue
            raise Unsent(f"{_base()}{path}: no answer ({e})") from None


def write(path: str, body: dict, key: str, carrier: str, token: str, timeout: float = WRITE_TIMEOUT, utf8: bool = False) -> dict:
    """`post` for a write one invocation sends under its own key. `post` itself resends a lost
    answer under that key within its budget, so the write needs no loop of its own. Not for a
    write that is a fresh request each time, or that has a deadline or a recovery of its own."""
    return post(path, body, key, carrier, token, timeout, utf8=utf8)


def _problem(e: urllib.error.HTTPError) -> dict:
    try:
        got = json.loads(e.read() or b"{}")
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def _request(e: urllib.error.HTTPError, problem: dict) -> str:
    """The id Go refused the request under, which its journal names, so a refusal is found there."""
    got = (e.headers.get(requestlog.HEADER) if e.headers else None) or problem.get("request")
    return got if isinstance(got, str) and requestlog.REQUEST_ID.fullmatch(got) else ""


def _retry_after(e: urllib.error.HTTPError) -> float | None:
    """The wait Go asked for, or None when it named none this client can read: then the answer
    is reported as it came."""
    value = (e.headers.get("Retry-After") or "").strip()
    if value.isdecimal():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value) if value else None
    except (TypeError, ValueError):
        return None
    return max(0.0, when.timestamp() - time.time()) if when else None


def settled(e: Refused) -> bool:
    """Whether Go's refusal means nothing was issued: it answered, and not with a request to
    wait. A 5xx answer leaves the request's outcome unknown."""
    return 400 <= e.status < 500 and e.status not in (408, 429)


def _current_machine_refusal(e: Refused) -> str:
    return refusal.resend(str(e), "from the session's current machine, or have the brain rebind the session to this one if its host was admitted again")


def _incarnation(provider: str, psession: str, runtime: str) -> dict:
    return {"harness": provider, "provider_session": psession, "runtime_id": runtime}


def observe(provider: str, psession: str, runtime: str) -> None:
    """The machine records an incarnation it saw: a harness with no hook of its own."""
    post("/incarnations", _incarnation(provider, psession, runtime), uuid.uuid4().hex,
         MACHINE_CARRIER, _machine_token())


def pending(ws: Path, session: str, provider: str | None = None, psession: str | None = None) -> bool:
    """Whether an enrolment of `session` was sent and not settled: this conversation's own, when named."""
    path = _pending_path(ws, session)
    return path.exists() if provider is None else _own_request(path, provider, psession) is not None


def pending_name(ws: Path, psession: str) -> str | None:
    """The name an unsettled enrolment already holds for this provider session."""
    for path in sorted(_pending_path(ws, "").parent.glob("*.enrolling")):
        try:
            request = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(request, dict) or not isinstance(request.get("key"), str) or not request["key"]:
            continue
        body = request.get("body")
        if not isinstance(body, dict) or body.get("provider_session") != psession:
            continue
        name = body.get("name")
        if isinstance(name, str) and name and _pending_path(ws, name) == path:
            return name
    return None


def _pending_path(ws: Path, session: str) -> Path:
    import ack  # noqa: E402
    p = ack.token_path(ws, session)
    return p.with_name(p.name + ".enrolling")


def _own_request(pending: Path, provider: str, psession: str) -> dict | None:
    """The unsettled request at `pending` when it is this conversation's.

    A request minted for another conversation under this name is not this one's to send: a
    rehome's target writes one, and the source, resumed after the move was abandoned, would
    otherwise enrol as the target. A conversation is its harness and its provider session."""
    try:
        request = json.loads(pending.read_text())
        asked = request.get("body") or {}
        if asked.get("provider_session") != psession or (asked.get("harness") or asked.get("provider")) != provider:
            return None
    except (OSError, ValueError, AttributeError):
        return None
    return request


@contextlib.contextmanager
def _enrolling(pending: Path):
    """One enrolment of a name at a time on this machine, held from the first look at its request to
    the last write: a lock on a file beside the request, which is itself replaced and removed."""
    fd = os.open(pending.with_name(pending.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            # The holder may be retrying its send for half a minute; the wait is said, once.
            print(f"waiting for this machine's other enrolment of {pending.name.removesuffix('.enrolling')[:8]}…",
                  file=sys.stderr, flush=True)
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


_READ_HERE = object()


def enrol(ws: Path, session: str, provider: str, psession: str, runtime: str, seen=_READ_HERE) -> dict:
    """Enrol `session` and store its credential. The request is written before it is sent, and an
    unsettled one is sent again as written, whatever process of that conversation asks: Go answers a key it has seen
    with the credential it issued, and refuses the key with any other body.

    `seen` is the stored token the caller decided to enrol on, None for none or for one it passed over
    to recover an unsettled request: a credential of this conversation stored since is another
    process's enrolment, taken instead of making a second. Read here when not given, as a caller
    here would: none while this conversation's request is unsettled, the stored token otherwise."""
    import ack  # noqa: E402
    pending = _pending_path(ws, session)
    pending.parent.mkdir(parents=True, exist_ok=True)
    if seen is _READ_HERE:
        # This conversation's unsettled request is what a caller here recovers, deciding on no credential.
        seen = None if _own_request(pending, provider, psession) else (ack.records(ws).get(session) or {}).get("token")
    before = seen
    with _enrolling(pending):
        # This conversation's unsettled request is sent again; with none, a credential of this
        # conversation stored since the caller decided is another process's enrolment, and this one's too.
        request = _own_request(pending, provider, psession)
        now = ack.records(ws).get(session) or {}
        if (request is None and now.get("token") != before and now.get("authority") == "coordination"
                and now.get("provider_session") == psession and now.get("provider") == provider):
            return {"credential": now["token"], "epoch": now.get("epoch")}
        return _enrol(ws, session, pending, request, provider, psession, runtime)


def _enrol(ws: Path, session: str, pending: Path, request: dict | None, provider: str, psession: str,
           runtime: str) -> dict:
    import ack  # noqa: E402
    if request is None:
        request = {"key": uuid.uuid4().hex,
                   "body": {"name": session, **_incarnation(provider, psession, runtime)}}
        atomic_file.write_atomic(pending, json.dumps(request), 0o600)
    body = request["body"]
    if "provider" in body:   # written before #6550; Go hashes the decoded request, so its key still answers
        body = {("harness" if k == "provider" else k): v for k, v in body.items()}
    try:
        answer = post("/sessions", body, request["key"], MACHINE_CARRIER, _machine_token())
    except Refused as e:
        if settled(e):
            # Nothing was issued, so the request is not one to recover: the next enrolment is a
            # new one, from the process that asks then.
            pending.unlink(missing_ok=True)
        raise
    # The harness the enrollment asked for is recorded with it: a Stop gate reads it to know
    # whether this harness's turn can be refused at all (doc 203 D6). The key was `provider`
    # before #6550 and is `harness` since, so an unsettled request written either way records
    # its harness; an enrolment minted before this carries none and its gate stands down until
    # the session enrols again.
    asked = request["body"]
    ack.store(ws, session, answer["credential"], asked["provider_session"],
              provider=asked.get("harness") or asked.get("provider"),
              authority="coordination", epoch=answer.get("epoch"))
    # The credential is on disk before the request that recovers it is gone.
    _durable(ack.token_path(ws, session))
    pending.unlink(missing_ok=True)
    return answer


def _durable(path: Path) -> None:
    """`path` and its directory entry survive a machine crash."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def bind(session: str, token: str, provider: str, psession: str, runtime: str,
         account_id: str | None = None) -> str:
    """The session binds the process it now runs in, and the account it spends from when it has
    one; the answer reads as the door's did."""
    try:
        post(f"/sessions/{session}/bindings",
             _incarnation(provider, psession, runtime) | ({"account_id": account_id} if account_id else {}),
             uuid.uuid4().hex, SESSION_CARRIER, token)
    except Unsent as e:
        return refusal.retry(str(e))
    except Refused as e:
        if e.code == "session-binding-moved":
            return _current_machine_refusal(e)
        if not settled(e):  # Go asked to wait past the retries, or did not say: the binding may land later
            return refusal.retry(str(e))
        if e.code in INVALID_TOKEN:
            return refusal.reconnect(f"unknown, detached or stale token for {session}")
        return reconnect(e, session=session)
    return f"bound: {psession} to {session}"


def detach(session: str, token: str, key: str | None = None, handover: str = "") -> str:
    """The session ends its own epoch, its handover checkpoint kept with it when it names one. A retry
    after a lost answer finds its token refused, which says only that the session can no longer act,
    never that it detached."""
    body = {"exit": "handover", "text": handover} if handover else {}
    try:
        post(f"/sessions/{session}/detachment", body, key or uuid.uuid4().hex, SESSION_CARRIER, token)
    except Unsent as e:
        return refusal.retry(str(e))
    except Refused as e:
        if (said := unrepairable(e, session)) is not None:
            return said
        if e.code == "session-binding-moved":
            return _current_machine_refusal(e)
        if e.code in INVALID_TOKEN:
            return refusal.reconnect(f"{session} can no longer act: its token is not valid")
        if e.status == 400 and handover:  # a handover Go does not take: sent again it fails again
            return refusal.resend(str(e), "a --handover that is the exit checkpoint's id")
        if e.status == 400:  # no handover was sent, so what Go refused is the session it names
            return reconnect(e, session=session)
        return refusal.retry(str(e))
    return f"detached: {session}"


def checkpoint(token: str, body: dict, session: str = "") -> tuple[str, bool]:
    """The session records its checkpoint (`POST /checkpoints`), its text or the pointer to a note,
    keyed by its occurrence, so a resend under `--retry` is answered from the first: the answer,
    naming the checkpoint's own id, and whether it may have been recorded unanswered, which only a
    resend under the occurrence settles."""
    kept = {"text": body["text"]} if "text" in body else {"note": body["note"], "note_sha256": body["note_sha256"]}
    sent = {"occurrence": body["id"], "boundary": body["boundary"], **kept,
            **({"card": body["card"]} if body.get("card") else {}),
            **({"learned": body["learned"]} if body.get("learned") else {})}
    try:
        answer = write("/checkpoints", sent, body["id"], SESSION_CARRIER, token)
    except Unsent as e:
        return refusal.retry(str(e)), True
    except Refused as e:
        if (said := unrepairable(e, session)) is not None:
            return said, False
        if e.code == "session-binding-moved":
            return _current_machine_refusal(e), False
        if e.code in INVALID_TOKEN:
            return refusal.reconnect("the session's token is not valid"), False
        if not settled(e):
            return refusal.retry(str(e)), True
        if e.code == "checkpoint-credential":
            # The refusal's own words say what rides the credential: str(e) already ends with the
            # line Go named, so no suffix repeats it.
            return refusal.resend(f"{e}: the checkpoint text contains credential-shaped content",
                                  "remove or reword that content, then send the checkpoint again"), False
        return refusal.answered("checkpoint", e), False
    got = answer.get("checkpoint") or {}
    dropped = got.get("dropped") or 0
    return f"checkpointed: {got['id']} {body['boundary']}" + (f" dropped: {dropped}" if dropped else ""), False


def read_now(path: str, token: str, timeout: float) -> dict:
    """One ask of `path` on the session's own enrolment, for a hook that must answer within
    `timeout` whatever the door does: never asked again. Raises `Refused` or `Unsent` as `get` does."""
    req = urllib.request.Request(_base() + path, headers=session_headers(token))
    try:
        with door.open_direct(req, timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        problem = _problem(e)
        raise _refused(e, problem) from None
    except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException, ValueError) as e:
        raise Unsent(f"{_base()}: no answer ({e})") from None


def checkpoint_now(session: str, token: str, timeout: float) -> dict | None:
    """The session's latest checkpoint at its current epoch, or None: one ask, for a hook that must
    answer within `timeout` whatever the door does. Raises `Refused` or `Unsent` as `get` does."""
    newest = read_now(f"/sessions/{urllib.parse.quote(session, safe='')}/checkpoints?epoch=current&limit=1",
                      token, timeout).get("checkpoints") or []
    return newest[0] if newest else None


def due_now(session: str, token: str, timeout: float) -> dict:
    """What the session's engagements owe an announce and what its Stop hook is to do (doc 203 D5):
    one bounded ask of `GET /sessions/{session}/due`, on the session's own enrolment, answered only
    about itself. Raises `Refused` or `Unsent` as `checkpoint_now` does; a caller with its own
    stand-downs treats both as no answer."""
    return read_now(f"/sessions/{urllib.parse.quote(session, safe='')}/due", token, timeout)


def checkpoint_read(session: str, token: str, which: str) -> tuple[str, dict | None]:
    """A checkpoint as this session is shown it: `latest`, its own newest at any epoch, or one by its
    id. The checkpoint, or why there is none to show and None."""
    path = (f"/sessions/{urllib.parse.quote(session, safe='')}/checkpoints?limit=1" if which == "latest"
            else f"/checkpoints/{urllib.parse.quote(which, safe='')}")
    try:
        got = get(path, token)
    except Unsent as e:
        return refusal.retry(str(e)), None
    except Refused as e:
        if (said := unrepairable(e, session)) is not None:
            return said, None
        if e.code == "session-binding-moved":
            return _current_machine_refusal(e), None
        if e.code in INVALID_TOKEN:
            return refusal.reconnect("the session's token is not valid"), None
        if not settled(e):
            return refusal.retry(str(e)), None
        return refusal.answered("checkpoint", e), None
    if which != "latest":
        return "", got
    newest = got.get("checkpoints") or []
    return ("", newest[0]) if newest else (f"{session} has no checkpoint recorded", None)


def acknowledge(session: str, token: str, directive: str) -> str:
    """The session acknowledges a directive delivered to it; the answer reads as the door's did. The
    key is the acknowledgement's own, so a retry after a lost answer is answered from the first."""
    key = hashlib.sha256(f"ack\n{session}\n{directive}".encode()).hexdigest()[:32]
    try:
        got = write(f"/sessions/{session}/directives/{directive}/acknowledgement", {}, key, SESSION_CARRIER, token)
    except Unsent as e:
        return refusal.retry(str(e))
    except Refused as e:
        if (said := unrepairable(e, session)) is not None:
            return said
        if e.code == "session-binding-moved":
            return _current_machine_refusal(e)
        if e.code in INVALID_TOKEN:
            return refusal.reconnect(f"unknown, detached or stale token for {session}")
        if not settled(e):
            return refusal.retry(str(e))
        if e.code == "directive-missing":
            # Nothing was sent to this session under that id: a mistyped id, which the brain cannot fix.
            return refusal.resend(f"no directive {directive} was sent to {session}: {e}",
                                  "with the id copied from the frame's directive field")
        # Absent, lapsed or another epoch's: settled where sending it again cannot change, and the
        # brain's to follow up.
        return refusal.refuse(f"directive {directive}: {e}",
                              hand_to=("the brain", f"blocked: {session} on directive {directive} refused"))
    if got.get("status") == "already-acknowledged":
        return f"already acknowledged: {directive}"
    return f"acked: {directive} by {session}"


def answer(session: str, token: str, request: str, generation: int, text: str) -> dict:
    """The seat's holder answers a member's request it was given as a say (EL3,
    go-el3-brain-bootstrap-design.md §2.5), on its own carrier, under the seat generation it held
    when it was given it. The key is the answer's own, so a retry after a lost answer is answered
    from the first. Raises `Refused` or `Unsent`."""
    key = hashlib.sha256(f"answer\n{session}\n{request}\n{generation}".encode()).hexdigest()[:32]
    return post(f"/brain/requests/{request}/answer", {"session": session, "generation": generation, "answer": text},
                key, SESSION_CARRIER, token)


def reply(session: str, token: str, generation: int, text: str, occurrence: str, request: str | None = None) -> dict:
    """The seat's holder speaks to the owner on the Direct line (documentation/steering/plans/5555-direct-line):
    unprompted, or about the request `request` names. The first reply about an unanswered request
    completes it; any later one is another message. The occurrence is the message's own name, so a
    resend after a lost answer is answered from the first. Raises `Refused` or `Unsent`."""
    body: dict = {"session": session, "generation": generation, "text": text}
    if request is not None:
        body["request"] = request
    return post("/brain/replies", body, _own_key("reply", session, occurrence), SESSION_CARRIER, token)


def _own_key(*parts: str) -> str:
    """A write's own key, from what makes it that write, so a retry after a lost answer is answered
    from the first rather than done twice."""
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:32]


def _paged(path: str, limit: int | None, after: str | None, extra: dict[str, str] | None = None) -> str:
    query = {k: v for k, v in (("limit", limit), ("next", after)) if v is not None}
    query.update(extra or {})
    return path + ("?" + urllib.parse.urlencode(query) if query else "")


def timer_list(token: str, limit: int | None = None, after: str | None = None, history: bool = False) -> dict:
    """The workspace's standing timers, a page of them; `history` adds the settled ones after
    them. Raises `Refused` or `Unsent`."""
    return get(_paged("/timers", limit, after, {"history": "true"} if history else None), token)


def timer_read(token: str, timer: str) -> dict:
    """One timer as it stands, with the obligation it carries. Raises `Refused` or `Unsent`."""
    return get(f"/timers/{timer}", token)


def timer_history(token: str, timer: str, limit: int | None = None, after: str | None = None) -> dict:
    """The firings of one timer, with their legs and any answer, a page of them. Raises `Refused`
    or `Unsent`."""
    return get(_paged(f"/timers/{timer}/firings", limit, after), token)


def timer_lodge(session: str, token: str, body: dict, key: str, seat: bool = False) -> dict:
    """A session lodges a timer on its own command route, or — `seat` — the holder lodges one on the
    seat's route at the generation it holds, which `body` must not name itself. `key` is the
    command's occurrence, so a retry after a lost answer is answered from the first. Raises
    `NotSeated`, `Refused` or `Unsent`."""
    if seat:
        body = {"generation": seat_generation(session, token), **body}
        return post(f"/sessions/{session}/seat/timers", body, key, SESSION_CARRIER, token)
    return post(f"/sessions/{session}/timers", body, key, SESSION_CARRIER, token)


def timer_change(session: str, token: str, timer: str, body: dict, key: str, seat: bool = False) -> dict:
    """A session cancels or snoozes its timer on the change route, or — `seat` — the holder does at
    the generation it holds. Raises `NotSeated`, `Refused` or `Unsent`."""
    if seat:
        body = {"generation": seat_generation(session, token), **body}
        return post(f"/sessions/{session}/seat/timers/{timer}/changes", body, key, SESSION_CARRIER, token)
    return post(f"/sessions/{session}/timers/{timer}/changes", body, key, SESSION_CARRIER, token)


def timer_answer(session: str, token: str, body: dict, key: str, seat: bool = False) -> dict:
    """The recipient answers a delivery by its exact id on the answers route, or — `seat` — the
    holder does at the generation it holds. Raises `NotSeated`, `Refused` or `Unsent`."""
    if seat:
        body = {"generation": seat_generation(session, token), **body}
        return post(f"/sessions/{session}/seat/timers/answers", body, key, SESSION_CARRIER, token)
    return post(f"/sessions/{session}/timers/answers", body, key, SESSION_CARRIER, token)


def seat_pool_box(session: str, token: str, machine: str, secret: str | None, key: str, purpose: str = "review") -> dict:
    """The holder enters the pool box `machine` with its provider key `secret` and purpose
    (`PUT /pool-boxes/{machine}`), or with none removes it, at the generation it holds (doc 220
    §3.3). The secret goes in the body alone. Raises `NotSeated`, `Refused` or `Unsent`."""
    body: dict = {"generation": seat_generation(session, token)}
    if secret is not None:
        body["key"] = secret
        if purpose != "review":
            body["purpose"] = purpose
    return post(f"/pool-boxes/{machine}", body, key, SESSION_CARRIER, token, method="DELETE" if secret is None else "PUT")


def seat_acquire(session: str, token: str, vacancy_generation: int) -> dict:
    """The session takes the seat while it is vacant, naming the vacancy it saw
    (go-unit9-authority-wire-design.md). Raises `Refused` or `Unsent`."""
    return post(f"/sessions/{session}/seat/acquisition", {"vacancy_generation": vacancy_generation},
                _own_key("seat.acquire", session, str(vacancy_generation)), SESSION_CARRIER, token)


def seat_take(session: str, token: str, generation: int) -> dict:
    """The owner's hand-opened session takes the seat over from its holder, naming the generation it
    saw held. Raises `Refused` or `Unsent`."""
    return post(f"/sessions/{session}/seat/takeover", {"generation": generation},
                _own_key("seat.take", session, str(generation)), SESSION_CARRIER, token)


def seat_hand(session: str, token: str, generation: int, to: str, to_epoch: int) -> dict:
    """The holder hands the seat to the session `to`, standing at `to_epoch`. Raises `Refused` or `Unsent`."""
    return post(f"/sessions/{session}/seat/handover", {"generation": generation, "to": to, "to_epoch": to_epoch},
                _own_key("seat.hand", session, str(generation), to, str(to_epoch)), SESSION_CARRIER, token)


def seat_renew(session: str, token: str, generation: int) -> dict:
    return post(f"/sessions/{session}/seat/renewal", {"generation": generation}, uuid.uuid4().hex, SESSION_CARRIER, token)


def seat_read(session: str, token: str, directives: list[str], seat_generation: int | None, ws: Path) -> None:
    """Record foreground frames this native session returned to its main loop.

    The Go authority, unlike the incumbent, records each semantic proof under a stable key. A
    returned seat generation is its frame's identity and must not be replaced by a newer read.
    """
    import ack  # noqa: E402
    if (ack.records(ws).get(session) or {}).get("authority") != "coordination":
        return
    ids = sorted({str(uuid.UUID(directive)) for directive in directives})
    if not ids and seat_generation is None:
        return
    generation = seat_generation if seat_generation is not None else globals()["seat_generation"](session, token)
    chunks = [ids[i:i + 16] for i in range(0, len(ids), 16)] or [[]]
    for i, directives in enumerate(chunks):
        seat = seat_generation is not None and i == 0
        body = {"generation": generation, "read": {"directives": directives, "seat": seat}}
        key = _own_key("seat.read", session, str(generation), str(seat), *directives)
        post(f"/sessions/{session}/seat/renewal", body, key, SESSION_CARRIER, token)


def seat_release(session: str, token: str, generation: int) -> dict:
    """The holder gives the seat up. Raises `Refused` or `Unsent`."""
    return post(f"/sessions/{session}/seat/release", {"generation": generation},
                _own_key("seat.release", session, str(generation)), SESSION_CARRIER, token)


def seat_retire(session: str, token: str, generation: int, because: str = "") -> dict:
    """The holder gives the seat up, asking Go's retire: a release that wants a current seat checkpoint,
    or a because. Its answer carries the brief of the seat it left. Raises `Refused` or `Unsent`."""
    body = {"generation": generation, **({"because": because} if because else {})}
    return post(f"/sessions/{session}/seat/retirement", body,
                _own_key("seat.retire", session, str(generation), because), SESSION_CARRIER, token)


def issue_directive(session: str, token: str, directive: str, to: str, to_epoch: int, generation: int, text: str,
                    checkpoint: str | None = None) -> dict:
    """The holder, at the seat generation it holds, directs the session `to` at `to_epoch`, handing it
    `checkpoint`'s text when it names one. `directive` is a UUID the caller mints once and sends again
    with a retry, which Go answers from the first. Raises `Refused` or `Unsent`."""
    body = {"id": directive, "to": to, "to_epoch": to_epoch, "generation": generation, "body": text}
    if checkpoint:
        body["checkpoint"] = checkpoint
    return write(f"/sessions/{session}/directives", body, _own_key("directive.issue", session, directive), SESSION_CARRIER, token)


def claim_name(token: str, key: str) -> dict:
    """The session claims the permanent name `key`; its own repeat is granted, another's is refused
    `name-claimed`. Raises `Refused` or `Unsent`."""
    return write("/names", {"key": key}, _own_key("name.claim", key), SESSION_CARRIER, token)


def checkout() -> Path:
    """The checkout a client runs in, the one its branch is read from: its origin, not the served
    root's, names a bare issue number or branch (#11130)."""
    return Path.cwd()


# What a client says when the checkout cannot name a bare number's or branch's repository: the form
# that names it instead.
NAME_THE_ISSUE = "name the issue as <verb>:<owner>/<name>#<n>, or run this in a checkout of that repository"


def card_repo(ws: Path | None = None, remedy: str = NAME_THE_ISSUE, token: str = "") -> str:
    """`owner/name` of the checkout's origin, the repository a bare issue number or branch is in. Go's
    wire names the repository an anchor is in; the client names it from the checkout the command runs
    in, where the branch and the issue numbers come from too, never from the served root (#11130).
    Given the session's `token`, a clone the machine placed is named by its source's current name
    (`current_repository`)."""
    from local_workspace import CheckoutUnnamed, checkout_repository
    anchor = ws if ws is not None else Path.cwd()
    try:
        repo = checkout_repository(anchor)
        return current_repository(anchor, repo, token) if token else repo
    except CheckoutUnnamed as e:
        why = str(e)
    except (Refused, Unsent) as e:
        raise SystemExit(f"this checkout's repository cannot be read: {e}") from None
    print(f"the checkout at {anchor} cannot name its repository: {why}", file=sys.stderr)
    raise SystemExit(f"this checkout cannot name its repository ({why}): {remedy}")


def current_repository(anchor: Path, repo: str, token: str) -> str:
    """The repository the checkout at `anchor` acts in, `checkout_repository`'s `repo` for it: for a
    clone the machine placed and recorded by GitHub's id, that source's current name as coordination
    reads it (#11130). The name the clone recorded at launch decides nothing after a rename, or once
    another repository takes it; an id the workspace reads no live source of is refused
    `repository-id-unread`. Raises `CheckoutUnnamed`, `Refused` or `Unsent`."""
    from local_workspace import placed_repository_id
    pinned = placed_repository_id(anchor)
    return repo if pinned is None else source_name(pinned, token)


def source_name(ident: int, token: str) -> str:
    """The name this workspace reads the repository of GitHub's id `ident` under. Raises `Refused`,
    `repository-id-unread` where it reads no live source of it, or `Unsent`."""
    from local_workspace import valid_repository
    answer = get(f"/sources/{ident}", token)
    name = answer.get("repo") if isinstance(answer, dict) else None
    if not isinstance(name, str) or not valid_repository(name):
        raise Unsent(f"coordination answered repository id {ident} with no repository")
    return name

def declare_card(card: str, name: str, anchors: dict, token: str, repo: str = "", triage: dict | None = None,
                 goal: dict | None = None, session: str = "", place: str = "") -> str:
    """The session declares its own card (`POST /cards`), which engages it as executor; Go answers
    a minted id whose declaration is the same one with that card. The key is the declaration's own,
    so a retry after a lost answer never mints a second card. `repo` names the repository of an
    anchor given by number alone, as `card_repo` reads it; one given as `owner/name#n` names its own
    (#11130). `place` is the repository a `repo:` word named for the card to launch in; `goal`, a birth's `{id, why, source?}`, contributes the
    card to its goal in the same command (#7005). A card `session` already executes is joined
    instead of declared beside — the one the declaration names (`--card`), the one carrying every
    named anchor or resolving an issue the declaration resolves, or, when none are named, the one live card it executes (#7634, #9509, #9568: an
    anchor-less declaration is how the take's card was twinned, and a named one how the scoped
    card was refused `card-exists` where its issue should have anchored it): its triage is the
    declaration's, and a goal, which joins a card only by an edge, is refused naming it — save on
    a named card, where the goal's declaration falls to the post and a resend of its birth is
    answered replayed. Raises `Refused` or `Unsent`."""
    if session:
        named = next((c for c in executing_cards(session, token, landed=True) if c["id"] == card), None) if card else None
        if named is not None and not goal:
            return _anchor_own_card(named, session, anchors, repo, token, triage, place)
        joined = _join_own_card(session, card, anchors, repo, token, triage, goal, place)
        if joined:
            return joined
    body: dict = {"id": card, "name": name}
    if anchors:
        body["anchors"] = [{"verb": verb, "repo": in_repo, "n": n}
                           for verb, in_repo, n in card_grammar.anchor_triples(anchors, repo)]
    if place:
        body["repo"] = place
    if triage:
        body["triage"] = triage
    if goal:
        body["goal"] = goal
    answer = write("/cards", body, _own_key("declare", card, json.dumps(body, sort_keys=True)),
                  SESSION_CARRIER, token)
    line = f"declared: {card}" + (" (replayed)" if answer.get("replayed") else "")
    if warning := answer.get("warning"):
        line += f"; warned: {warning}"
    return line


def _placed(card: dict, place: str, session: str) -> str:
    """The refusal of a `repo:` naming another repository than the one the card it joins works in, or
    "": for a join that adds nothing, so the card's placement is the one read. One that adds sends its
    `repo:` with the anchors, and Go holds it against the placement they leave."""
    held = str(card.get("repo") or "").lower()
    if not place or not held or held == place.lower():
        return ""
    return refusal.refuse(f"not declared: card {card['id']} works in {held}, not {place}",
                          hand_to=("the brain", f"say: {session} token <t> my work is in {place}, and my card "
                                                f"{card['id']} works in {held}"))


def _join_own_card(session: str, minted: str, anchors: dict, repo: str, token: str,
                   triage: dict | None, goal: dict | None, place: str = "") -> str:
    """The line for a declaration that joined the live card `session` already executes — the one
    carrying every anchor it names, or one resolving an issue the declaration resolves, or, when
    it names none, the only one — or "" when there is none to join. A card the cards read says landed
    (its work merged, its executor done) is none to join (#11315). A card resolving the same issue
    is the issue's work, so the declaration's other anchors join it rather than mint a twin beside
    it (#10896: a take's card resolving the issue, then a declaration resolving it and advancing
    another). The card a retry of this very declaration minted is no card to join: it falls
    through to the post, which Go answers replayed."""
    wanted = set(card_grammar.anchor_triples(anchors, repo))
    # A card whose work landed and whose session said done awaits the keeper: the next declaration
    # is the next task's, never that card's (#11315). Naming it with --card still joins it.
    every = executing_cards(session, token, landed=True)
    if any(c["id"] == minted for c in every):
        # A retry of this very declaration, its card still standing — landed, even, with the next
        # task's declared beside it: the post answers it replayed, whatever else the session holds.
        return ""
    held = [c for c in every if not _landed(c)]
    if wanted:
        resolved = {k for k in wanted if k[0] == "resolves"}
        held = [c for c in held if wanted <= (have := _standing_anchors(c)) or resolved & have]
    if not held:
        return ""
    ids = ", ".join(c["id"] for c in held)
    if len(held) > 1:
        if not wanted:
            return refusal.refuse(f"not declared: {session} already executes {len(held)} live cards ({ids}); "
                                  f"an anchor-less declaration cannot say which is the work's card",
                                  hand_to=("the brain", f"say: {session} token <t> which of {ids} does the new work belong to, "
                                                       f"or have it declared with its issue's resolves:<n>"))
        return refusal.refuse(f"not declared: {session} already executes {len(held)} live cards for these anchors ({ids})",
                              hand_to=("the brain", f"say: {session} token <t> which of {ids} is my card for these anchors"))
    joined = held[0]["id"]
    if goal:
        return refusal.refuse(f"not declared: {session} already executes {joined}, which {'is its card for these anchors' if wanted else 'is the only live card it executes'}; "
                              f"a goal joins a card by an edge: edge.py {session} link {joined} part-of {goal['id']} <why>",
                              send="/2mw2lt:connect")
    if not wanted <= _standing_anchors(held[0]):
        return _anchor_own_card(held[0], session, anchors, repo, token, triage, place)
    if placed := _placed(held[0], place, session):
        return placed
    if triage:
        write(f"/cards/{joined}/triage",
              {**triage, "why": f"declared by {session} on the card it already executes"},
              _own_key("declare.triage", joined, triage["criticality"], triage["size"]), SESSION_CARRIER, token)
    return f"bound: {joined}, the card {session} already executes for these anchors" if wanted else \
        f"bound: {joined}, the only live card {session} executes"


def _standing_anchors(card: dict) -> set:
    """The card's standing anchors, each as (verb, repository, n), the repository lower-cased."""
    return {(a.get("verb"), str(a.get("repo")).lower(), a.get("n")) for a in card.get("anchors") or []
            if not a.get("ended")}


def _anchor_own_card(card: dict, session: str, anchors: dict, repo: str, token: str,
                     triage: dict | None, place: str = "") -> str:
    """The line for a declaration naming the live card `session` executes: the card keeps its name
    and the declaration's anchors it lacks are added to it, its triage set — the executor's way to
    give a live card an issue after the fact (#9568: the scoped card the worker executes gains the
    issue filed for it, where the same declaration was refused `card-exists` and a take minted a
    twin beside it). A resend of the declaration that minted the card lands here too, its anchors
    already carried; one carrying a goal never does — it falls to the post, which answers a resend
    of the goal's birth replayed. The anchors it adds go as one command (#11130), with the
    `repo:` the declaration named, which Go holds against where the card works once they are added,
    so a refusal of any of them adds none. Each send is its own request, not keyed from its body: an
    anchor the seat ended and a later declaration restores must add again, not answer the first send
    from the record. A declaration adding nothing is held to its `repo:` here, against where the card
    works now."""
    joined = card["id"]
    wanted = set(card_grammar.anchor_triples(anchors, repo))
    added = sorted(wanted - _standing_anchors(card))
    if added:
        write(f"/cards/{joined}/anchors", _anchor_set(added, [], place=place), uuid.uuid4().hex, SESSION_CARRIER, token)
    elif placed := _placed(card, place, session):
        return placed
    if triage:
        write(f"/cards/{joined}/triage",
              {**triage, "why": f"declared by {session} on the card it already executes"},
              _own_key("declare.triage", joined, triage["criticality"], triage["size"]), SESSION_CARRIER, token)
    if added:
        return f"bound: {joined}, the card {session} executes, which now carries " + \
            ", ".join(f"{verb} {in_repo}#{n}" for verb, in_repo, n in added)
    return f"bound: {joined}, the card {session} already executes"

def edge_card(card: str, unlink: bool, kind: str, to: dict, why: str, token: str,
              how: str = "", source: str = "") -> str:
    """The session links, or ends a link on, the card it executes (`POST /cards/{card}/links` or
    `.../unlinks`). The key is the edge's own, so a retry after a lost answer is answered from the
    first rather than drawn twice. Raises `Refused` or `Unsent`."""
    body: dict = {"kind": kind, "why": why}
    body.update(to)
    if how:
        body["how"] = how
    if source:
        body["source"] = source
    verb = "unlink" if unlink else "link"
    write(f"/cards/{card}/{'unlinks' if unlink else 'links'}", body,
         _own_key(verb, card, json.dumps(body, sort_keys=True)), SESSION_CARRIER, token)
    return f"{verb}ed: {card} {kind}"


# The most the platform keeps of one file, and the most the agent's relay passes on.
FILE_MAX = 20 << 20


def _file(r) -> bytes:
    """The bytes of the file a route gives, whole: a 200 of its own media type, as long as it said."""
    kind, stated = r.headers.get_content_type(), r.headers.get("Content-Length", "")
    if r.status != 200 or kind != "application/octet-stream" or not stated.isdecimal() or int(stated) > FILE_MAX:
        raise ValueError(f"no file in the answer: {r.status} {kind}, {stated or 'no'} bytes stated")
    data = r.read()
    if len(data) != int(stated):
        raise ValueError(f"the file broke off at {len(data)} of {stated} bytes")
    return data


def get(path: str, token: str, timeout: float = 10.0, raw: bool = False, keep_status: bool = False):
    """One read on the session's carrier, asked again while Go answers 429 or 503, under the
    bounded backoff a write uses and honouring Retry-After: a read repeats safely, and a wait
    Go names is waited out before the answer is called refused. A read the wire lost is asked
    again within one budget the call owns, one line of progress per ask (#5974). The answer is its
    JSON object, or for a route that gives a file's own bytes, `raw`, those bytes (`_file`). Raises
    `Refused` or `Unsent` as a write does. With `keep_status`, a refusal whose body cannot be read is
    raised at once as that refusal; without it the read's own failure is raised."""
    started, attempts = time.monotonic(), 0
    again = door.resender(started, f"session: {path}", action="asking again")
    renewed = False
    while True:
        req = urllib.request.Request(_base() + path, headers=session_headers(token))
        try:
            with door.open_direct(req, timeout) as r:
                return _file(r) if raw else json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                problem = _problem(e)
            except (OSError, http.client.HTTPException) as why:
                if not keep_status:
                    raise
                # At once: an ask that then goes unanswered would report that in this refusal's place.
                raise _refused(e, {"detail": f"its reason was not read ({type(why).__name__})"}) from None
            if not renewed and _renewed(e, problem, req.get_header(MACHINE_CARRIER.capitalize())):
                renewed = True
                continue
            paced = (e.headers.get("Retry-After") or "").strip() if e.headers else ""
            pause = _retry_after(e) if e.code in (429, 503) and paced else None
            if pause is None:
                if gateway_down(e.code, paced, problem) \
                        and (wait := again(f"the gateway answered {e.code}")) is not None:
                    sleep(wait)
                    continue
            else:
                attempts += 1
                if attempts < RETRY_ATTEMPTS and time.monotonic() - started + pause <= RETRY_LIMIT:
                    sleep(pause)
                    continue
            raise _refused(e, problem) from None
        except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException, ValueError) as e:
            if (wait := again(f"no answer ({e})")) is not None:
                sleep(wait)
                continue
            raise Unsent(f"{_base()}{path}: no answer ({e})") from None


def machines_here(token: str) -> str:
    """The workspace's machines as a launch's `on` may name them, for a refusal of one it named
    wrongly: each by its name and registration, or its registration alone when it reports no name."""
    try:
        items = get("/machines", token).get("items") or []
    except (Refused, Unsent) as e:
        return f"the machines here could not be read ({e})"
    named = [f"{m['name']} ({m['id']})" if m.get("name") else m["id"] for m in items if m.get("id")]
    return f"machines here: {', '.join(named)}" if named else "no machine reaches this workspace"


def cards_in(state: str, token: str):
    """Every card of a state, page by page: a hundred to a page, and the cards route has no filter
    for a session's own. A read that stops at the first page misses every card past it."""
    page = f"/cards?state={state}"
    while page:
        listed = get(page, token)
        yield from listed.get("cards") or []
        nxt = listed.get("next")
        page = f"/cards?state={state}&next=" + urllib.parse.quote(nxt, safe="") if nxt else ""


def live_cards(token: str):
    return cards_in("live", token)


def executing_cards(session: str, token: str, landed: bool = False) -> list[dict]:
    """Every live card this session executes — its executor engagements, not merely planned ones —
    in the cards read's order: what a branch claim chooses among when it names no card. A card the
    cards read says landed (its work merged, its executors done, awaiting the keeper) is left out
    while the session executes another, so the next task's card, declared beside it, is what an
    unnamed claim or announce picks (#11315); `landed=True` reads every card, as a named one is
    looked up, and with only landed cards left they are all there is."""
    out = []
    for card in live_cards(token):
        # Live, not merely unended: an earlier epoch's engagement stays unended. An engagement
        # read without `live` is not taken, so no card's title is guessed (#4469).
        if any(e.get("session") == session and e.get("role") == "executor" and e.get("live") is True
               for e in card.get("executors") or []):
            out.append(card)
    return out if landed else _unlanded(out)


def _unlanded(cards: list[dict]) -> list[dict]:
    """The cards without the landed ones, while any is not landed: with only landed cards left they
    are all there is (#11315)."""
    fresh = [c for c in cards if not _landed(c)]
    return fresh or cards


def _landed(card: dict) -> bool:
    """Whether the cards read says the card's work landed and its executors are done: the keeper's
    to conclude, and none a declaration joins (#11315)."""
    return bool((card.get("board") or {}).get("landed"))


class ConcludedClaim(ValueError):
    """A claim found no live card because the card its session executes is concluded; the message
    already says what to do."""


def concluded_executing(session: str, token: str) -> list[dict]:
    """The concluded cards a session still holds a live executor engagement on: the cards read
    behind a claim leaves a concluded card out, and it is the only reason a session that executes
    a card can find none to claim on."""
    return [c for c in cards_in("concluded", token)
            if any(e.get("session") == session and e.get("role") == "executor" and e.get("live") is True
                   for e in c.get("executors") or [])]


def executing_card(session: str, token: str) -> dict | None:
    """The live card this session executes — its executor engagement, not a merely planned one —:
    what a branch claim's announce defaults its doing to, the brain having ruled there is no
    separate claim primitive (2026-10-08). Of several, the first the cards read answers."""
    cards = executing_cards(session, token)
    return cards[0] if cards else None


def status(session: str, token: str, key: str, body: dict) -> dict:
    """The session's own status on Go's route (EL1a slice 2), under the invocation's occurrence id:
    a resend through `--retry` is answered from the first, and a fresh invocation writes a new row.
    Raises `Refused` or `Unsent`."""
    return write(f"/sessions/{session}/status", body, key, SESSION_CARRIER, token)


def wait(session: str, token: str, key: str, body: dict) -> dict:
    """The session's own wait on Go's route (go-waits-design.md decision 8), under the invocation's
    occurrence id: a resend through `--retry` answers the wait the first registered. Raises
    `Refused` or `Unsent`."""
    return write(f"/sessions/{session}/waits", body, key, SESSION_CARRIER, token)


def cancel_wait(session: str, token: str, key: str, wait: str) -> dict:
    """The session ends one of its own open waits on Go's cancellation route, under the invocation's
    occurrence id: a resend through `--retry` is answered from the first. Raises `Refused` or `Unsent`."""
    return write(f"/sessions/{session}/waits/{wait}/cancellation", {}, key, SESSION_CARRIER, token)


def join(session: str, token: str, key: str, code: str) -> dict:
    """The session asks its person's phone to approve the install waiting on `code`, under the
    invocation's occurrence id. Raises `Refused` or `Unsent`."""
    return write(f"/sessions/{session}/joins", {"code": code}, key, SESSION_CARRIER, token)


def raise_need(token: str, key: str, body: dict) -> dict:
    """The session's ask or recommendation on Go's needs route (EL4 decision 7), under the
    invocation's occurrence id. Raises `Refused` or `Unsent`."""
    return write("/needs", body, key, SESSION_CARRIER, token)


def _delete(path: str, host: str | None) -> dict:
    """The path as coordination is told it: with its host only where that is not this machine, as an older one knows it."""
    return {"path": path, "host": host} if host else {"path": path}


def allow_delete(session: str, token: str, path: str, key: str, timeout: float, host: str | None = None) -> dict:
    """The yes a person typed to a delete (doc 236): sent once, since a hook has no time for a resend. Raises `Refused`
    or `Unsent`."""
    return post(f"/sessions/{session}/deletes/yes", _delete(path, host), key, SESSION_CARRIER, token, timeout, resend=False, utf8=True)


def spend_delete(session: str, token: str, path: str, key: str, timeout: float, host: str | None = None) -> dict:
    """The guard's spend of a person's yes to a delete, sent once as `allow_delete` is."""
    return post(f"/sessions/{session}/deletes/spend", _delete(path, host), key, SESSION_CARRIER, token, timeout, resend=False, utf8=True)


def announce_branch(session: str, token: str, branch: str, ws: Path, key: str,
                    harness: str = "", account: str = "", card: dict | None = None,
                    resolved: dict | None = None, repo: str = "", doing: str = "") -> str:
    """A branch claim is an announce (the brain's ruling, 2026-10-08): the doing defaults to the
    executed card's title, and the repository names the branch, which binds it to the card. A
    `doing` given by a session that executes no live card declares the card it names first, its id
    the workspace's, session's, repository's and branch's own so a rerun replays it, and the claim binds to it:
    a launch naming no card otherwise leaves its worker unable to claim a branch or gate. A card
    given (`card`, one this session executes as the cards read answers) is named to the claim,
    which binds the branch to it over the card the session engaged last (#5352); `resolved` is the
    same read's answer handed in so the cards are read once, naming no card to the claim. `repo`
    names a branch in another of the team's repositories, the checkout's origin otherwise. There
    is no separate claim primitive on the wire. Answers the card it bound and the branch it
    displaced, or `REJECTED` with why nothing bound (#5084). Raises `ValueError` when no card names
    doing, `Refused` or `Unsent` as a write does."""
    named = card is not None
    card = card or resolved or executing_card(session, token)
    if card is None and doing:
        repo = repo or card_repo(checkout(), token=token)
        wire = _own_key("announce.card", _base(), session, repo, branch)[:24]
        # A card's name is one line of at most 80 characters, as Go holds it; the doing stays whole.
        name = " ".join(doing.split())
        name = name if len(name) <= 80 else name[:79].rstrip() + "…"
        declare_card(wire, name, {}, token)
        card, named = {"id": wire, "name": name}, True
    if card is None:
        concluded = concluded_executing(session, token)
        if concluded:
            raise ConcludedClaim("; ".join(
                f"{c.get('id')} ({c.get('name')}) is concluded, so a branch cannot be claimed on it" for c in concluded)
                + ": the seat can unconclude it, or declare a new card")
        raise ValueError(f"no live card of {session}'s names doing to announce")
    body: dict = {"state": "announce", "doing": doing or card["name"], "branch": branch, "repo": repo or card_repo(checkout(), token=token)}
    if named:
        body["card"] = card["id"]
    if harness:
        body["harness"] = harness
    if account:
        body["account"] = account
    answer = status(session, token, key, body)
    bound = answer.get("bound")
    if bound:
        return f"bound: {bound['branch']} to card {bound['card']}" + (
            f", displacing {bound['displaced']}" if bound.get("displaced") else "")
    why = answer.get("unbound")
    if why == "held-by-a-live-session":
        # The card is this session's now, but another session still enrolled bound its branch and
        # works it (#7678): name that session, and the claim on a card of this session's own.
        holders = sorted({b["by"]["session"] for b in card.get("branches") or []
                          if not b.get("ended") and (b.get("by") or {}).get("kind") == "session"
                          and (b.get("by") or {}).get("session") not in (None, session)})
        who = ", ".join(holders) or "another session"
        return refusal.refuse(f"not bound: card {card['id']} ({card['name']}) holds a branch {who} bound and still works",
                              send=[(f"taking: branch {branch} --card <id> token <t>",
                                     "naming a card of your own, which the brain engages you on if you have none")])
    if why:
        if why in UNBOUND:
            return refusal.refuse(f"not bound: {why}", send=UNBOUND[why])
        return refusal.refuse(f"not bound: {why}",
                              hand_to=("the brain", f"say: {session} token <t> my branch claim bound no card, {why}"))
    return f"announced on {branch}; the daemon did not say what it bound"


# Why an announce's branch claim bound nothing, and what the session sends instead (#5084). The
# others, the owner or the seat having taken the branch from the card or another card holding it,
# are the brain's to settle.
UNBOUND = {
    "no-executed-card": [("declare: <session> token <t> card <ulid> <name> [<verb>:<n>[,<n>] …]",
                          "first, then claim the branch again")],
    "trunk": [("taking: branch <name> token <t>", "for the branch the work is on, since a trunk is never a card's")],
    "card-unknown": [("taking: branch <name> --card <id> token <t>",
                      "with a card id as the cards read answers it, for no card holds the one named")],
    "card-not-executed": [("taking: branch <name> --card <id> token <t>",
                           "with a card this session executes, declaring the card first if it should execute another")],
    "repository-unheld": [("taking: branch <name> in <owner>/<name> token <t>",
                           "naming a repository one of the team's workspaces serves or its sources read")],
}


def issue_cards(cards, repo: str, n: int) -> list[dict]:
    """The live cards among `cards` that resolve `repo#n`, by an anchor still standing."""
    return [c for c in cards
            if any(a.get("verb") == "resolves" and a.get("n") == n and str(a.get("repo")).lower() == repo.lower()
                   and not a.get("ended") for a in c.get("anchors") or [])]


def _executing(card: dict, session: str | None = None) -> bool:
    return any(e.get("role") == "executor" and e.get("live") is True and (session is None or e.get("session") == session)
               for e in card.get("executors") or [])


def claim_issue(session: str, token: str, repo: str, n: int, key: str = "") -> str:
    """An issue claim engages the session on the issue's live card, taking it as its executor: the
    card the session already executes is reported bound, and the one live card resolving the issue
    is taken when no session executes it — a seat-directed worker joins the card it was sent to
    rather than minting a duplicate beside it (#6846, #7188). Taking a card from its present
    executor is the seat's or the owner's, never a claim's (Go's `card-executed`), so a card
    another session executes is named with its executor for the brain to place, and with several
    live cards resolving the issue the claim names them and refuses, guessing none. When no live
    card resolves the issue, the one card the session executes that no live anchor places — the
    seat's scoped card, whose issue was filed only after (#9568) — gains the issue's anchor instead
    of a twin minted beside it; several such cards are named and none guessed, and a card an anchor
    already places keeps its issue, the claim minting the new work's own card. The declared card's
    id and key are the claim's own, so a rerun after a lost answer is answered from the first rather
    than minting a second permanent card. A take is keyed by its invocation (`key`, the occurrence
    id), never by the pair: a take, the seat's disengagement and a take again are three commands,
    and a permanent key would replay the first and report a binding that no longer stands. Raises
    `Refused` or `Unsent`."""
    cards = list(live_cards(token))
    resolving = issue_cards(cards, repo, n)
    mine = next((c for c in resolving if _executing(c, session)), None)
    if mine:
        return f"bound: {mine['id']}, the live card of {repo}#{n}, which {session} already executes"
    if len(resolving) == 1:
        card = resolving[0]
        executors = ", ".join(str(e.get("session")) for e in card.get("executors") or []
                              if e.get("role") == "executor" and e.get("live") is True)
        if executors:
            return refusal.refuse(f"not taken: {card['id']}, the live card of {repo}#{n}, is executed by {executors}",
                                  hand_to=("the brain", f"say: {session} token <t> the card of {repo}#{n} is {card['id']}, "
                                                       f"executed by {executors}; place me on it or leave it theirs"))
        write(f"/cards/{card['id']}/engagements", {"session": session, "role": "executor"},
              _own_key("claim.take", session, card["id"], key), SESSION_CARRIER, token)
        return f"bound: {card['id']}, the live card of {repo}#{n}"
    if resolving:
        ids = ", ".join(c["id"] for c in resolving)
        return refusal.refuse(f"not taken: {len(resolving)} live cards resolve {repo}#{n} ({ids})",
                              hand_to=("the brain", f"say: {session} token <t> which of {ids} do I take for {repo}#{n}"))
    unplaced = [c for c in _unlanded([c for c in cards if _executing(c, session)])
                if not any(not a.get("ended") for a in c.get("anchors") or [])]
    if len(unplaced) > 1:
        ids = ", ".join(c["id"] for c in unplaced)
        return refusal.refuse(f"not taken: {session} executes {len(unplaced)} live cards no anchor places ({ids}); "
                              f"the issue's card among them is not for a take to guess",
                              hand_to=("the brain", f"say: {session} token <t> which of {ids} does {repo}#{n} belong to"))
    if unplaced:
        held = unplaced[0]
        write(f"/cards/{held['id']}/associations", {"anchor": {"verb": "resolves", "repo": repo, "n": n}},
              _own_key("claim.anchor", session, held["id"], repo, str(n), key), SESSION_CARRIER, token)
        return f"bound: {held['id']}, the card {session} executes, now resolving {repo}#{n}"
    card = _own_key("claim.card", session, repo, str(n))[:24]
    body = {"id": card, "name": f"{repo}#{n}",
            "anchors": [{"verb": "resolves", "repo": repo, "n": n}]}
    answer = write("/cards", body, _own_key("claim", session, repo, str(n)), SESSION_CARRIER, token)
    return f"declared: {card}" + (" (replayed)" if answer.get("replayed") else "")


def read_seat(token: str) -> dict:
    """The seat as Go holds it, for #4404's client verbs."""
    return get("/seat", token)


class NotSeated(Exception):
    """The session does not hold the seat on Go: the holder is another, or nobody."""


def seat_generation(session: str, token: str) -> int:
    """The seat generation `session` holds, as Go reads it now. Go has no lease token: a seat verb
    is the holder's own credential at this generation, and a command at a stale one is refused.
    Raises `NotSeated`, `Refused` or `Unsent`."""
    seat = read_seat(token)
    if seat.get("holder") != session:
        raise NotSeated("nobody holds the seat" if seat.get("holder") is None
                        else "this token does not hold the lease")
    return int(seat["generation"])


# A goal's steward is granted these card verbs on what its stewardship covers (doc 198 §3): a scope
# only when born part of a goal (#8121).
STEWARD_CARD_VERBS = ("retier", "scope")
# Go's refusal of a session that steers nothing covering what it acts on: the refusal each granted
# operation keeps for a session holding neither the seat nor a stewardship.
_NOT_STEWARD = frozenset({"seat-not-holder", "executor-required", "seat-required"})


def seat_or_steward(session: str, token: str, send):
    """`send(generation)` for a verb doc 198 grants a goal's steward. The holder sends it at the
    generation it holds; any other session sends it at 0 for Go to judge its stewardship, and Go's
    refusal of one that steers nothing is raised as `NotSeated`, as the seat check would have."""
    try:
        generation = seat_generation(session, token)
    except NotSeated as why:
        try:
            return send(0)
        except Refused as e:
            if e.code in _NOT_STEWARD:
                raise NotSeated(f"{why}, and it steers no goal covering this ({e.code})") from None
            raise
    return send(generation)


def standing_epoch(token: str, name: str) -> int | None:
    """The epoch `name` stands at, from the fleet the brain reads, or None when it is not enrolled."""
    for item in get("/sessions", token).get("items") or []:
        if item.get("name") == name:
            return int(item["epoch"])
    return None


def relay(session: str, token: str, to: str, epoch: int | None, text: str, key: str, checkpoint: str | None = None) -> str:
    """The holder's directive to `to`, at `epoch` or the one it stands at, or a goal's steward's to a
    session its launches started, at generation 0, which no seat holds (doc 198 D6), handing it
    `checkpoint`'s text when it names one. `key` is the send's occurrence id, so a retry after a lost
    answer is answered from the first. Raises `NotSeated`, `Refused` or `Unsent`."""
    if epoch is None:
        epoch = standing_epoch(token, to)
        if epoch is None:
            raise Refused(404, "session-not-enrolled", "to",
                          title=f"No session named {to} is enrolled in this workspace. Relay to a name the roster shows.")
    directive = str(uuid.UUID(_own_key("relay.directive", session, key)))
    answer = seat_or_steward(session, token, lambda generation: issue_directive(session, token, directive, to, epoch, generation, text, checkpoint))
    # A steward's directive to a busy session waits behind the one it holds (doc 198 D6).
    if answer.get("status") == "queued":
        return f"queued: {answer.get('id', directive)} for {to}@{epoch}, behind the directive it holds"
    return f"relayed: {answer.get('id', directive)} to {to}@{epoch}"


def seat_need(session: str, token: str, kind: str, need: str, reason: str = "", words: str = "", channel: str = "") -> str:
    """The holder promotes one of the brain's Needs You rows to the owner, disposes of it with a
    reason the owner can read, or records on one of the owner's rows the answer the owner gave
    somewhere else, as `words` given `channel` (#6325) (`POST /needs/{need}/transitions`). The key
    is the transition's own, so a rerun after a lost answer is answered from the first. Raises
    `NotSeated`, `Refused` or `Unsent`."""
    seat_generation(session, token)
    body = {"kind": kind, "reason": reason}
    if kind == "out-of-band":
        body = {"kind": kind, "words": words, "channel": channel}
    write(f"/needs/{need}/transitions", body, _own_key("seat.need", session, need, kind, reason, words, channel), SESSION_CARRIER, token)
    if kind == "out-of-band":
        return f"answered out of band: {need}"
    return f"{kind}d: {need}"


def seat_close(session: str, token: str, need: str, ground: str, reason: str = "", words: str = "", channel: str = "",
               choices: list | tuple = ()) -> str:
    """The holder closes one of the owner's rows on a ground the owner reads (#13726, doc 234,
    `POST /needs/{need}/transitions`): answered, with the owner's `words` given `channel` and the
    offered `choices` they take, which returns an ask's answer to its asker; or done, overtaken or
    retracted, with the seat's `reason`. Keyed by the close itself, so a rerun after a lost answer is
    answered from the first. Raises `NotSeated`, `Refused` or `Unsent`."""
    seat_generation(session, token)
    # Every part given is sent, whatever the ground: Go refuses one that belongs to another ground, rather
    # than this client dropping it and closing the row on what is left.
    body = {"kind": "close", "ground": ground, **({"reason": reason} if reason else {}), **({"words": words} if words else {}),
            **({"channel": channel} if channel else {}), **({"choices": list(choices)} if choices else {})}
    # Each part framed by its length, so no newline in a label or a quote makes two closes one key.
    framed = "".join(f"{len(p)}:{p}" for p in (ground, reason, words, channel, *choices))
    write(f"/needs/{need}/transitions", body, _own_key("seat.need", session, need, "close", framed),
          SESSION_CARRIER, token, utf8=True)
    return f"closed, {ground}: {need}"


def seat_answer_ask(session: str, token: str, need: str, choices: list, words: str) -> str:
    """The holder answers a session's ask on its queue (`POST /needs/{need}/transitions`), keyed by
    the answer itself, so a rerun after a lost answer is answered from the first. Raises
    `NotSeated`, `Refused` or `Unsent`."""
    seat_generation(session, token)
    body = {"kind": "answer", "choices": choices, "text": words}
    write(f"/needs/{need}/transitions", body, _own_key("seat.need", session, need, "answer", words, *choices), SESSION_CARRIER, token)
    return f"answered: {need}"


def seat_propose_close(session: str, token: str, rows: list, key: str) -> str:
    """The holder puts the owner's rows it would close to the owner as one ask (`POST /needs`), which
    the owner's answer alone acts on. Keyed by the line's own key. Raises `NotSeated`, `Refused` or
    `Unsent`."""
    seat_generation(session, token)
    answer = write("/needs", {"kind": "ask", "closes": rows}, key, SESSION_CARRIER, token)
    return f"proposed: {answer['need']['id']}, {len(rows)} to close once the owner answers"


def account_shown(account: dict) -> str:
    """An account as the seat names it: its vendor, then its alias with its ID beside it, or its ID alone."""
    alias, short_id = account.get("alias"), account.get("short_id")
    return f"{account.get('vendor')} " + (f"{alias} ({short_id})" if alias else str(short_id))


def seat_launch(session: str, token: str, body: dict, key: str) -> str:
    """The holder, or a goal's steward by floor for its goal's cards, asks capacity for a worker
    (`POST /launches`), keyed by the line's own key so a rerun after a lost answer is answered from
    the first. Raises `NotSeated`, `Refused` or `Unsent`."""
    answer = seat_or_steward(session, token, lambda _: write("/launches", body, key, SESSION_CARRIER, token))
    account = answer.get("account")
    harness = f" {body['harness']}" if body.get("harness") else ""
    on = ""
    if account:
        on = f" on {account_shown(account)}, brought by {account['brought_by']}"
    preferred = answer.get("preferred_harness")
    nudge = (f" — {preferred['machine']} prefers {preferred['harness']} for {preferred['vendor']}"
             "; leave the harness out to let placement choose") if preferred else ""
    if answer.get("outcome") == "refused":
        return f"launch refused: {answer['id']}{harness}{on}: {answer.get('refused')}"
    if answer.get("outcome") == "session":
        return f"launched: {answer['id']}{harness}{on}{_overloaded(answer.get('host_overloaded'))}{nudge}"
    if answer.get("state") == "admitted":
        return f"launching: {answer['id']}{harness}{on}{_overloaded(answer.get('host_overloaded'))}{nudge}"
    how = answer.get("how")
    if answer.get("state") == "withdrawn":
        # Ended at its publish, a pinned account barred or off, its pinned machine gone: not waiting.
        if how:
            return f"launch withdrawn: {answer['id']}{harness}{on}: {how} [{answer.get('reason')}]"
        return f"launch withdrawn: {answer['id']}{harness}{on}: {answer.get('reason')}"
    # A wait a vendor's peak holds carries Go's way through it, the exact verb that frees it.
    remedy = f"\n{answer['remedy']}" if answer.get("remedy") else ""
    if how:
        return (f"launch waiting: {answer['id']}{on}: {how} [{answer.get('reason') or answer.get('state')}]"
                f"{_reclaimable(answer.get('reclaimable'))}{remedy}")
    return f"launch waiting: {answer['id']} {answer.get('reason') or answer.get('state')}{on}{_reclaimable(answer.get('reclaimable'))}{remedy}"


def _overloaded(host: dict | None) -> str:
    """The measured load of an overloaded host the launch was placed on, as the brain reads it."""
    if not host:
        return ""
    said = []
    one, five, cores = host.get("load_one"), host.get("load_five"), host.get("logical_cores")
    if five is not None and cores:
        if one is not None:
            said.append(f"load 1m {one:.1f}/{cores}, 5m {five:.1f}/{cores}")
        else:
            said.append(f"load {five:.1f}/{cores}")
    if host.get("memory_used") is not None:
        said.append(f"memory {host['memory_used'] * 100:.0f}%")
    return "; host-overloaded: " + ", ".join(said)


def _reclaimable(sessions: list | None) -> str:
    """The sessions a launch waiting for room names, each as its standing reads: kept, with until and
    why, or what it is doing since when, and stale."""
    if not sessions:
        return ""
    said = []
    for s in sessions:
        st = s["standing"]
        if st.get("keep"):
            keep = st["keep"]
            words = f"kept until {keep['until'][11:16]} UTC{', over' if keep['over'] else ''}: {keep['reason']}"
        else:
            words = st.get("activity") or "never read"
            if st.get("since"):
                words += f" since {st['since'][11:16]} UTC"
            if st.get("stale"):
                words += ", stale"
        said.append(f"{s['name']} ({words})")
    return "; reclaimable: " + ", ".join(said)


def seat_withdraw(session: str, token: str, launch: str, key: str) -> str:
    """The holder withdraws a launch still waiting (`POST /launches/{launch}/withdrawal`), keyed by the
    line's own key. Raises `NotSeated`, `Refused` or `Unsent`."""
    seat_generation(session, token)
    answer = write(f"/launches/{launch}/withdrawal", {}, key, SESSION_CARRIER, token)
    return f"withdrawn: {answer.get('id', launch)}"


def gate_cancel(session: str, token: str, gate: str, key: str, reason: str | None = None) -> dict:
    """Withdraw a gate commission (`POST /gates/{gate}/cancellation`): the session's own, or one its
    card's departed commissioner left, with no body; with `reason`, any of the workspace's as the
    seat, at the generation this session holds (#11925). Raises `NotSeated`, `Refused` or `Unsent`."""
    body = {} if reason is None else {"generation": seat_generation(session, token), "reason": reason}
    return write(f"/gates/{gate}/cancellation", body, key, SESSION_CARRIER, token)


def seat_cancel(session: str, token: str, action: str, key: str) -> str:
    """The holder withdraws an action still only offered (`POST /actions/{action}/cancel`), keyed by
    the line's own key. Raises `NotSeated`, `Refused` or `Unsent`."""
    seat_generation(session, token)
    answer = write(f"/actions/{action}/cancel", {}, key, SESSION_CARRIER, token)
    return f"cancelled: {answer['kind']} {answer.get('id', action)}"


def seat_action(session: str, token: str, body: dict, key: str, placed: bool = False) -> str:
    """The holder asks the machine a session runs on to wake, control, retire, rehome, park or interrupt it
    (`POST /actions`), keyed by the line's own key so a rerun after a lost answer is answered from
    the first. A goal's steward wakes, parks, retires and interrupts the sessions its launches started.
    `placed` marks a rehome naming its vendor and no account, whose answer names the account placement
    chose, said after the vendor. Raises `NotSeated`, `Refused` or `Unsent`."""
    answer = seat_or_steward(session, token, lambda _: write("/actions", body, key, SESSION_CARRIER, token))
    doing = {"wake": "waking", "control": "controlling", "retire": "retiring", "rehome": "rehoming", "park": "parking", "interrupt": "interrupting", "answer": "responding"}[body["kind"]]
    value = body.get("value") or ""
    if placed and answer.get("account"):
        words = value.split()
        value = " ".join([*words[:2], answer["account"], *words[2:]])
    value = f" {value}" if value else ""
    # A retire whose machine's credential no longer reaches the workspace is ended by the seat's
    # own command (#7227), not offered to a machine: the answer's state says which happened.
    state = {"pending": "offered", "retired": "ended: its machine is gone"}.get(answer["state"], answer["state"])
    return f"{doing}: {answer['id']} {body['to']}{value}, {state}"


def seat_keep(session: str, token: str, verb: str, body: dict, key: str) -> str:
    """The holder keeps a session idle on purpose (`POST /sessions/{session}/keep`) or clears its
    keep (`.../unkeep`), under its own session and keyed by the line's own key, so a rerun after a
    lost answer is answered from the first. A goal's steward keeps the sessions its launches started.
    Raises `NotSeated`, `Refused` or `Unsent`."""
    answer = seat_or_steward(session, token, lambda _: write(f"/sessions/{session}/{verb}", body, key, SESSION_CARRIER, token))
    if verb == "unkeep":
        return f"unkept: {answer['session']}, kept for {answer['reason']}"
    return f"kept: {answer['session']} until {answer['until']} because {answer['reason']}"


def seat_peak_override(session: str, token: str, verb: str, body: dict, key: str) -> str:
    """The holder overrides a vendor's peak freeze (`POST /sessions/{session}/peak-overrides`) or
    ends the override (`.../peak-overrides/end`), keyed by the line's own key, so a rerun after a
    lost answer is answered from the first. Raises `NotSeated`, `Refused` or `Unsent`."""
    seat_generation(session, token)
    if verb == "peak-override-end":
        answer = write(f"/sessions/{session}/peak-overrides/end", body, key, SESSION_CARRIER, token)
        return f"peak override ended: {answer['override']['vendor']}"
    answer = write(f"/sessions/{session}/peak-overrides", body, key, SESSION_CARRIER, token)
    o = answer["override"]
    return f"peak override: {o['vendor']} {o['work']} until {o['until'][11:16]} UTC: {o['why']}"


def seat_burn(session: str, token: str, body: dict, key: str) -> str:
    """Start or stop on the owner's word. A retry reports the burn as it stands now."""
    seat_generation(session, token)
    answer = write("/accounts/burn", body, key, SESSION_CARRIER, token)
    state = "stopped"
    if end := answer.get("burn_by"):
        state = f"until {end[:16].replace('T', ' ')} UTC"
    return f"burn: {answer['vendor']} {body['account_id']} {state}, {answer['scope']}"


def seat_spend_mode(session: str, token: str, body: dict, key: str) -> str:
    """The holder sets how an account is spent in the team (`POST /accounts/mode`, doc 230 D2) on the
    owner's ask, keyed by the line's own key so a rerun after a lost answer is answered from the first.
    Go keeps it as the seat's act with the owner's words (#12595). Under the owner's live burn the word
    sets the base the burn returns to, and the burn runs on. Raises `NotSeated`, `Refused` or `Unsent`."""
    seat_generation(session, token)
    answer = write("/accounts/mode", body, key, SESSION_CARRIER, token)
    said = f"spend mode: {answer['vendor']} {body['account_id']} is {answer['base_mode']}"
    if answer.get("mode") == "burn" and answer.get("burn_by"):
        said += f", under the owner's burn until {answer['burn_by'][:16].replace('T', ' ')} UTC, which returns it to that"
    return said


def seat_regroup(session: str, token: str, reason: str, request: str, key: str) -> str:
    """The holder asks for a regroup by hand (`POST /sessions/{session}/regroups`). `request` names
    the invocation, so a resend under it returns the regroup the first raised or joined. Raises
    `NotSeated`, `Refused` or `Unsent`."""
    seat_generation(session, token)
    answer = write(f"/sessions/{session}/regroups", {"reason": reason, "request_id": request}, key, SESSION_CARRIER, token)
    how = "raised" if answer["status"] == "created" else "joined the day's pending"
    return (f"regroup: {how} regroup {answer['regroup']}; run the regroup, then "
            f"`answer: token @lease {answer['episode']} acted|considered because <why>`")


def seat_answer(session: str, token: str, episode: str, body: dict, key: str) -> str:
    """The holder answers a snapshot (`POST /sessions/{session}/signals/{episode}/answer`), under its
    own session and keyed by the line's own key, so a rerun after a lost answer is answered from the
    first. Raises `NotSeated`, `Refused` or `Unsent`."""
    seat_generation(session, token)
    answer = write(f"/sessions/{session}/signals/{episode}/answer", body, key, SESSION_CARRIER, token)
    if answer["status"] == "superseded":
        return f"answered: {episode}, recorded; a newer snapshot is the one still to answer"
    return f"answered: {episode}, {body['verdict']}"


def intervened(session: str, token: str, card: str, cause: str, why: str, key: str) -> str:
    """The holder records an act no verb sees (`POST /interventions`) at its seat generation.
    `key` is the line's occurrence, so a resend after a lost answer records nothing twice.
    Raises `NotSeated`, `Refused` or `Unsent`."""
    body = {"card": card, "cause": cause, "why": why, "generation": seat_generation(session, token)}
    write("/interventions", body, _own_key("intervention.record", session, key), SESSION_CARRIER, token)
    return f"intervened: {card} {cause}"


def production(session: str, token: str, act: str, arg: str, key: str) -> str:
    """The holder holds production on its release, releases its hold, or retries an attempt
    (`POST /production/<act>`, documentation/ci/34 §5), at the generation it holds. Go admits it only
    for the seat of the workspace serve's watch wakes. `key` is the line's occurrence, so a resend
    after a lost answer writes nothing twice. Raises `NotSeated`, `Refused` or `Unsent`."""
    generation = seat_generation(session, token)
    body = {"generation": generation, **({"why": arg} if act == "hold" else {"attempt": arg} if act == "retry" else {})}
    answer = write(f"/production/{act}", body, _own_key(f"production.{act}", session, key), SESSION_CARRIER, token)
    if act == "hold":
        return f"held: production, by {answer['by']} at generation {generation}; a release cut now waits for its release"
    if act == "release":
        if answer.get("fleet_held"):
            stood = "the seat's hold" if answer["released"] else "no hold of the seat's stood"
            return f"released: {stood}; the fleet's hold still holds production until the fleet is released"
        return "released: production; the next pass deploys the newest release" if answer["released"] else "released: no hold stood"
    return f"retry: the next pass deploys again after attempt {answer['attempt']}, if it is still the latest release's"


def lift(session: str, token: str, kind: str, repo: str, at: int | str, reason: str, key: str) -> str:
    """The holder lifts a gate series one round past its ceiling (`POST /gates/lifts`): a review's
    by its pull request, a critique's by its branch, at the generation it holds. `key` is the line's
    occurrence id, so a resend after a lost answer is answered from the first rather than lifting
    twice. Raises `NotSeated`, `Refused` or `Unsent`."""
    generation = seat_generation(session, token)
    body = {"kind": kind, "repo": repo, "generation": generation, "reason": reason,
            **({"pr": at} if kind == "review" else {"branch": at})}
    write("/gates/lifts", body, _own_key("gate.lift", session, key), SESSION_CARRIER, token)
    return f"lifted: review {repo}#{at}" if kind == "review" else f"lifted: critic {repo} {at}"


def series_floor(session: str, token: str, kind: str, repo: str, at: int | str, floor: str, reason: str, key: str) -> str:
    """The rung a gate series' rounds are held to (`POST /gates/floors`, #9789): a review's by its
    pull request, a critique's by its branch. Go runs it as the seat while this session holds it, and
    as a goal's steward on the card holding the series' branch now, at generation 0, within the
    stewardship's ceiling (#9792). `key` is the line's occurrence id, so a resend after a lost answer
    is answered from the first. Answers what the floor reached. Raises `NotSeated`, `Refused` or
    `Unsent`."""
    body = {"kind": kind, "repo": repo, "floor": floor, "why": reason, **({"pr": at} if kind == "review" else {"branch": at})}
    answer = seat_or_steward(session, token, lambda _: write("/gates/floors", body, _own_key("gate.floor", session, key), SESSION_CARRIER, token))
    series = f"review {repo}#{at}" if kind == "review" else f"critic {repo} {at}"
    return f"floored: {series} at {floor}; {answer.get('reach', '')}".rstrip("; ")


def series_aim(session: str, token: str, repo: str, pr: int, machine: str, why: str, key: str) -> str:
    """The seat aims a review series' next round at a machine, by the name a launch gives one
    (`POST /gates/aims`). `key` is the line's occurrence id, so a resend after a lost answer is
    answered from the first. Raises `Refused` or `Unsent`."""
    write("/gates/aims", {"repo": repo, "pr": pr, "machine_name": machine, "why": why}, _own_key("gate.aim", session, key), SESSION_CARRIER, token)
    return f"aimed: review {repo}#{pr} at {machine}; its next round takes it, once"


def abandon(session: str, token: str, target: str, epoch: int, reason: str, key: str) -> str:
    """The holder abandons an ended epoch no machine observed running a model
    (`POST /gates/abandonments`) at the generation it holds. `key` is the line's occurrence id, so a
    resend after a lost answer is answered from the first. Raises `NotSeated`, `Refused` or `Unsent`."""
    body = {"session": target, "epoch": epoch, "generation": seat_generation(session, token), "reason": reason}
    write("/gates/abandonments", body, _own_key("gate.abandon", session, key), SESSION_CARRIER, token)
    return f"abandoned: {target} epoch {epoch}"


# The parts a bench is kept per (go-gate-failure-attribution-design.md §2), as a lift names them.
BENCH_DIMENSIONS = ("model", "route", "account", "machine", "signed-out")


def bench_lift(session: str, token: str, first: str, second: str, reason: str, key: str) -> str:
    """The holder ends a bench (`POST /gates/bench-lifts`) at the generation it holds: one part's, as
    `<dimension> <key>` names it in the bench's reason, or a judge's by its vendor and model. `key` is
    the line's occurrence id, so a resend after a lost answer is answered from the first. Raises
    `NotSeated`, `Refused` or `Unsent`."""
    names = {"dimension": first, "key": second} if first in BENCH_DIMENSIONS else {"vendor": first, "model": second}
    body = {**names, "generation": seat_generation(session, token), "reason": reason}
    write("/gates/bench-lifts", body, _own_key("gate.bench.lift", session, key), SESSION_CARRIER, token)
    return f"lifted: bench {first} {second}"


def raise_owner(session: str, token: str, title: str, text: str, need: str = "", about: str = "") -> int:
    """The holder raises every member's subscribed browser (`POST /sessions/{session}/push/raises`)
    at the generation it holds, and answers how many pushes Go queued. Each raise is its own: a
    resend after a lost answer is refused for the window the first spent, never sent twice.
    Raises `NotSeated`, `Refused` or `Unsent`."""
    body = {"generation": seat_generation(session, token), "title": title, "text": text,
            **({"need": need} if need else {}), **({"session": about} if about else {})}
    return int(post(f"/sessions/{session}/push/raises", body, uuid.uuid4().hex, SESSION_CARRIER, token)["enqueued"])


def speak_room(session: str, token: str, text: str) -> dict:
    """The holder says and shows one short line on the workspace's linked bodies
    (`POST /sessions/{session}/body/speaks`) at the generation it holds, answered with what each
    body did: said, shown, refused with its reason, or no body linked. Each speak is its own: a
    resend after a lost answer is refused for the window the first spent, never spoken twice.
    Raises `NotSeated`, `Refused` or `Unsent`."""
    body = {"generation": seat_generation(session, token), "text": text}
    return post(f"/sessions/{session}/body/speaks", body, uuid.uuid4().hex, SESSION_CARRIER, token)


# A card verb on Go: the work route it posts to, and its body from the verb's own fact
# (`card_grammar.built`). A verb absent here is one this client sends no write for.
def _card_write(fact: dict, repo: str) -> tuple[str, dict] | None:
    state, card = fact["state"], fact["card"]
    if state == "card-scoped":
        body: dict = {"id": card, "name": fact["name"], "track": fact["track"]}
        anchors = fact.get("anchors") or {}
        if anchors:
            body["anchors"] = [{"verb": v, "repo": in_repo, "n": n}
                               for v, in_repo, n in card_grammar.anchor_triples(anchors, repo)]
        if fact.get("repo"):
            body["repo"] = fact["repo"]
        if fact.get("major"):
            body["major"] = True
        if fact.get("triage"):
            body["triage"] = fact["triage"]
        if fact.get("goal"):
            body["goal"] = fact["goal"]
        if fact.get("executor"):
            body["executor"] = fact["executor"]
        return "/cards", body
    if state in ("card-branch", "card-unbranch"):
        # An ending carries the reason every ending records; Go refuses its absence.
        return (f"/cards/{card}/{'associations' if state == 'card-branch' else 'dissociations'}",
                {"branch": {"repo": fact["repo"], "branch": fact["branch"]},
                 **({"why": fact["why"]} if fact.get("why") else {})})
    if state == "card-session":
        return (f"/cards/{card}/engagements",
                {"session": fact["session"], "role": fact["role"],
                 **({"stage": fact["stage"]} if fact.get("stage") else {}),
                 **({"why": fact["why"]} if fact.get("why") else {})})
    if state == "card-retiered":
        return f"/cards/{card}/stages/{fact['stage']}/retier", {"floor": fact["floor"], "why": fact["why"]}
    if state == "card-unsession":
        return f"/cards/{card}/disengagements", {"session": fact["session"],
                                                 **({"why": fact["why"]} if fact.get("why") else {})}
    if state == "card-concluded":
        return f"/cards/{card}/conclusion", {"evidence": fact["evidence"], **({"keep_branch": True} if fact.get("kept") else {})}
    if state == "card-unconcluded":
        return f"/cards/{card}/unconclusion", {"why": fact.get("why", "")}
    if state == "card-retired":
        return f"/cards/{card}/retirement", {"why": fact["why"]}
    if state == "card-reclassified" and fact["field"] == "state" and fact["after"] == "live":
        return f"/cards/{card}/revival", {"why": fact["why"]}
    if state == "card-reclassified" and fact["field"] == "track":
        return f"/cards/{card}/track", {"track": fact["after"], "why": fact["why"]}
    if state == "card-reclassified" and fact["field"] == "major" and fact["after"] in ("major", "ordinary"):
        return (f"/cards/{card}/corrections",
                {"field": "major", "after": "true" if fact["after"] == "major" else "false", "why": fact["why"]})
    if state == "card-reclassified" and fact["field"] in ("name", "priority"):
        return f"/cards/{card}/corrections", {"field": fact["field"], "after": fact["after"], "why": fact["why"]}
    if state in ("card-link", "card-unlink"):
        body = {k: fact[k] for k in ("kind", "to_card", "to_issue", "to_goal", "why", "how", "source") if k in fact}
        return f"/cards/{card}/{'links' if state == 'card-link' else 'unlinks'}", body
    return None


# What the seat ruled Go will not keep (2026-10-09, #4812): refused with why, never as a verb Go
# is said to lack.
RULED_OUT = {
    "card reclassify significance": "a Go card has no significance, and nothing on Go reads one (#4812)",
    "card outcome": "Go has no outcome brief (#4812)",
    "effort": "a Go card has no effort (#4812)",
    "authorship establish": "Go attests a model only from what the machine observed (#4812)",
}


def ruled_out(what: str) -> str | None:
    """The seat's refusal of `what`, a verb Go will not keep, or None. The seat cannot add what Go
    does not hold; only the owner reverses the ruling."""
    reason = RULED_OUT.get(what)
    return None if reason is None else refusal.refuse(
        reason, hand_to=("the owner", f"ask: <session> token <t> reopen {reason}"), to="seat")


def seat_card(session: str, token: str, verb: str, fact: dict, repo: str, key: str) -> str:
    """The seat's card verb on Go's work routes, which run it as the seat while this session holds
    it. `key` is the invocation's occurrence: a resend under `--retry` is answered from the first,
    and a fresh invocation is a fresh write, so the same verb after its undo is made again.
    Raises `NotSeated`, `Refused`, `Unsent`, or `LookupError` for a verb this client sends no write for."""
    if fact["state"] == "card-reanchored":
        return seat_reanchor(session, token, fact, repo)
    planned = _card_write(fact, repo)
    if planned is None:
        what = f"{verb} {fact['field']}" if fact["state"] == "card-reclassified" else verb
        raise LookupError(f"card {what}: this client sends Go no write for it")
    path, body = planned
    send = lambda _: write(path, body, _own_key("seat.card", session, key), SESSION_CARRIER, token)
    if verb == "scope" and fact.get("goal"):
        # A scope into a goal from a session not holding the seat is its goal's steward's, or else
        # Go makes it a declaration (doc 198 §3): the card's author is said, not assumed.
        try:
            send(seat_generation(session, token))
        except NotSeated:
            by = (send(0).get("card") or {}).get("by") or {}
            if by.get("kind") != "steward":
                return f"declared: card {fact['card']}, by {by.get('kind', 'unknown')} {by.get('session', '')}".rstrip()
    elif verb in STEWARD_CARD_VERBS and verb != "scope":
        seat_or_steward(session, token, send)
    else:
        seat_generation(session, token)
        send(0)
    return f"carded: card {fact['card']}"


def over_branches(token: str, card: str, rest: list[str]) -> str:
    """Go's `conclusion-over-branches`, said as Python said it (cards.py _conclusion_over_branches):
    the branches the card still holds, and the lines that conclude it. A merge Go has not read yet
    reads as no merge, so concluding with the branch kept is the line for that too: the card lands
    once Go reads the merge."""
    try:
        branches = [b for b in get(f"/cards/{card}", token).get("card", {}).get("branches") or []
                    if not b.get("ended") and b.get("repo") and b.get("branch")]
    except (Refused, Unsent):
        branches = []
    held = ", ".join(f"{b['repo']} {b['branch']}" for b in branches) or "a branch"
    return refusal.refuse(
        f"card {card} holds {held}, and Go reads it as not landed: no merge read, or a pull request still open",
        send=[(f"card: token <lease token> conclude {shlex.join(rest)} --branch-is-the-work",
               "if its pull request merged before Go read it, or the branch is still the work"),
              *((f"card: token <lease token> unbranch {card} {b['repo']} {b['branch']} <why>", "if the work landed another way")
                for b in branches)],
        to="seat")


def seat_reanchor(session: str, token: str, fact: dict, repo: str) -> str:
    """The seat's reanchor: the card's live anchors become the fact's, sent whole as the set the seat
    wants, which Go reads against the card's live anchors under its lock and applies in one
    transaction (#11130). Ending what the set does not name goes before adding what the card lacks,
    so a resolving anchor is replaced by one in another repository, a refusal of any part leaves
    every anchor as it was, and an anchor a worker added after the seat last read the card is
    replaced too, never kept beside the set. Each send is its own request, not keyed from its body: a
    later reanchor restoring an anchor must move it again, not answer from the first's record.
    Raises `NotSeated`, `Refused` or `Unsent`."""
    seat_generation(session, token)
    card = fact["card"]
    wanted = sorted(set(card_grammar.anchor_triples(fact.get("after"), repo)))
    post(f"/cards/{card}/anchors", {"set": [{"verb": verb, "repo": in_repo, "n": n} for verb, in_repo, n in wanted],
                                    "why": fact["why"]}, uuid.uuid4().hex, SESSION_CARRIER, token)
    return f"carded: card {card}"


def _anchor_set(add, end, why: str = "", place: str = "") -> dict:
    """The body of one `POST /cards/{card}/anchors`, or {} when there is nothing to move: the anchors
    to add and to end, each (verb, repository, n), the endings' why, and the repository a `repo:`
    word named, which Go holds against where the card works once the set has moved."""
    if not add and not end:
        return {}
    body: dict = {}
    if add:
        body["add"] = [{"verb": verb, "repo": in_repo, "n": n} for verb, in_repo, n in add]
    if end:
        body["end"] = [{"verb": verb, "repo": in_repo, "n": n} for verb, in_repo, n in end]
        body["why"] = why
    if place:
        body["repo"] = place
    return body

def _need_line(audience: str, need: dict) -> str:
    what = " ".join(f"{need.get('session') or ''} {need.get('kind')}: {need.get('question') or ''}".split())
    return f"{audience} {need['id']} {what if len(what) <= 200 else what[:199] + '…'}"


def backlog(session: str, token: str) -> str:
    """Every Needs You row Go holds open for the seat and for the owner, one line each, as the
    incumbent's `backlog:` answers: `<brain|owner> <id> <what>`. Go's seat queue is the brain's.
    Raises `NotSeated`, `Refused` or `Unsent`."""
    seat_generation(session, token)
    lines = [_need_line(marker, need) for audience, marker in (("seat", "brain"), ("owner", "owner"))
             for need in get(f"/needs?audience={audience}", token).get("needs") or []]
    return "\n".join(lines) or "backlog: nothing open"


def _roster_line(item: dict) -> str:
    cards = item.get("cards") or []
    told = f"; executing {', '.join(cards)}" if cards else ""
    delivery = ""
    if item["state"] == "enrolled":
        presence = item.get("presence") if item.get("detached_since") is None else None
        if presence == "stream":
            delivery = "; stream held"
        elif presence == "reach":
            delivery = "; reached"
        else:
            from machine_harness import of
            harness = of(item.get("harness"))
            delivery = "; stream down" if harness and harness.holds else "; not reached"
    return f"{item['name']} {item['epoch']} {item['state']} - on {item.get('machine_registration') or item.get('machine') or '-'}{delivery}{told}"


def roster(session: str, token: str, include_gone: bool) -> str:
    """Raises `NotSeated`, `Refused` or `Unsent`."""
    seat_generation(session, token)
    items = get("/sessions?gone=1" if include_gone else "/sessions", token).get("items") or []
    return "\n".join(_roster_line(item) for item in items) or "roster: empty"


def say(session: str, token: str, occurrence: str, text: str, to: str | None = None, *, inform: bool = False) -> str:
    """The session's say on Go (go-session-say-design.md): to `to`, or to the brain when none is
    named. The occurrence makes a resend the same say. The answer names what happened to the
    words: handed to a stream that stood, or spooled for the session's next hold (#5674). An
    inform's says it starts no turn, or a speaker waits on a reply nothing woke the brain for.
    Raises `Refused` or `Unsent`."""
    body = {"occurrence": occurrence, "text": text, **({"to": to} if to else {}),
            **({"inform": True} if inform else {})}
    answer = write(f"/sessions/{session}/says", body, _own_key("say", session, occurrence), SESSION_CARRIER, token)
    if answer.get("state") == "unheard":
        return f"nobody holds the seat; kept on the brain's Needs You as unheard:{answer.get('id')}"
    if inform:
        read = ("it starts no turn, and is read with their next waking frame" if answer.get("held")
                else "it starts no turn; queued until they hold, and read with their next waking frame")
        return (f"informed {answer.get('to')}@{answer.get('epoch')} as {answer.get('id')}: {read}"
                + ("" if to else "; a question, blocker or decision the brain owes is said with --ask"))
    if answer.get("held"):
        return f"delivered to {answer.get('to')}@{answer.get('epoch')} as {answer.get('id')}: their stream holds"
    return f"queued for {answer.get('to')}@{answer.get('epoch')} as {answer.get('id')}: queued until they hold"
