"""An agent's credential on the client side (doc 85 §3): the secret this OS user was enrolled
with, and the short-lived credential it is exchanged for, kept fresh for whichever process on
the machine asks first.

One file per door under `~/.config/2mw2lt/credentials/`, mode 0600, holding the secret, the
pair the console bound it to, and the last credential issued. The machine is never stated from
that file: every exchange states the hardware it is made from (doc 143 §4). The agent and the door scripts
run as the same OS user and read the same file.
"""
from __future__ import annotations

import contextlib
import dataclasses
import errno
import fcntl
import hashlib
import itertools
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import bearer_file
import spool

HEADER = "X-Steering-Agent-Credential"   # the door's `principal.AGENT_HEADER`


class NoCredential(Exception):
    """This pair is enrolled and has no usable credential. The request is not sent: sent bare
    it would reach whois and succeed, and the broken renewal would say nothing (doc 85 §3).
    `status` is the console's, when it answered with a refusal, and `code` its own name for it."""

    def __init__(self, message: str, status: int | None = None, code: str = ""):
        super().__init__(message)
        self.status = status
        self.code = code


# The `code` of a NoCredential that asking again cannot change: only a new enrolment can.
ENROL_AGAIN = "enrol-again"


class RefusedHere(NoCredential):
    """This machine's own files refused the step — a placement's enrolment at the door, a lock planted
    as a symlink, two credentials neither says came from the other — so coordination was not asked."""


def home() -> Path:
    return Path(os.environ.get("STEERING_CREDENTIALS_DIR") or Path.home() / ".config" / "2mw2lt" / "credentials")


def path_for(door: str) -> Path:
    return home() / f"{hashlib.sha256(door.rstrip('/').encode()).hexdigest()[:16]}.json"


def _read(p: Path) -> dict | None:
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or not d.get("door"):
        return None
    # A native enrolment spends its approval's secret at the exchange and keeps the credential.
    return d if d.get("secret") or (d.get("native") and d.get("credential")) else None


def _held(p: Path) -> dict:
    """The enrolment at `p` read again under its lock. One gone meanwhile was moved, as the door
    rewrite moves a credential to its address door, or removed: renewing the copy read before the
    lock would write it back where nothing wants it."""
    d = _read(p)
    if d is None:
        raise NoCredential(f"{p} was moved or removed while this renewal waited for it; ask again")
    return d


def _write(p: Path, d: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    spool.write_atomic(p, json.dumps(d), mode=0o600)


def open_lock(p: Path) -> int:
    """The lock a renewal of the enrolment at `p` takes, opened refusing to follow a symlink: this
    directory is one a worker can write (#9211), and a lock planted as a symlink would otherwise
    open, or create, a file outside it (#9212). `ELOOP` is that refusal."""
    try:
        return os.open(p.with_suffix(".lock"), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise RefusedHere(f"the credential lock {p.with_suffix('.lock')} is a symbolic link, "
                               "which a renewal never follows: remove it") from e
        raise


_holding = threading.local()


@contextlib.contextmanager
def locked(p: Path):
    """The enrolment at `p` under its door's lock, `<hash>.lock` beside it. Taken again in a thread
    already holding it, it is held as it is: flock on a second descriptor would wait on this process
    forever. The exchange this module keeps apart from the enrolment (`exchanging`) shares it."""
    key = str(p.with_suffix(".lock"))
    held = getattr(_holding, "locks", None)
    if held is None:
        held = _holding.locks = set()
    if key in held:
        yield
        return
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = open_lock(p)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        held.add(key)
        try:
            yield
        finally:
            held.discard(key)
    finally:
        os.close(lock)


def exchanging(p: Path) -> Path:
    """Where an install's exchange for the door of `p` is kept until it succeeds: apart from the
    enrolment, which keeps the credential it replaces until then, and named so no reader of
    enrolments (`*.json`) takes it for one."""
    return p.with_suffix(".pending")


def enrolment_tag(p: Path) -> str | None:
    """The tag of whoever wrote the enrolment at `p`: a join's placement (`placement:<id>`), or none
    for an install's."""
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    return d.get("enrolment") if isinstance(d, dict) else None


class LockRefused(NoCredential):
    """The door's lock could not be taken, so nothing at the door was asked or changed."""


@dataclasses.dataclass
class Outcome:
    """What `end` did with one file at a door, the enrolment or the exchange kept beside it: what its
    revocation said, or why it failed; whether it was removed, or why it was kept."""
    path: Path
    revoked: str | None = None
    refused: Exception | None = None
    removed: bool = False
    kept: str | None = None


@dataclasses.dataclass
class Ended:
    """What `end` did at a door: whose the enrolment was when another's (`held_by`, nothing then
    done), and each file's own outcome."""
    held_by: str | None = None
    files: list[Outcome] = dataclasses.field(default_factory=list)


def end(p: Path, enrolment: str | None = None, *, anyone: bool = False, revoke: bool = True,
        keep_unrevoked: bool = False) -> Ended:
    """Revoke on coordination and remove the enrolment at `p`, and an exchange kept beside it, as one
    step under the door's lock: whose it is is decided before anything is asked, and no other writer
    comes between the revocation and the removal. Only `enrolment`'s is ended (none: an install's),
    or whosever it is with `anyone`. `revoke=False` asks nothing of coordination; a file whose
    revocation failed is kept with `keep_unrevoked`. One holding nothing live on coordination
    (`_admitted_nothing`, `_nothing_live`) is removed with nothing to revoke. Another's enrolment at
    `p` is left; an install's own exchange beside it is still ended. `LockRefused` when the lock
    cannot be taken."""
    ended = Ended()
    try:
        holding = locked(p)
        holding.__enter__()
    except (NoCredential, OSError) as e:
        raise LockRefused(f"the lock {p.with_suffix('.lock')} could not be taken: {e}") from e
    try:
        files = (p, exchanging(p))
        if p.exists() and not anyone and (tag := enrolment_tag(p)) != enrolment:
            # Another's enrolment is left as it is; the install's own exchange beside it is still its.
            ended.held_by = tag or "an install's"
            files = (exchanging(p),) if enrolment is None else ()
        for f in files:
            if not f.exists():
                continue
            o = Outcome(f)
            ended.files.append(o)
            if revoke and (lapsed := _nothing_live(f)):
                o.revoked = lapsed
            elif revoke:
                try:
                    o.revoked = revoke_native(f)
                except (NoCredential, OSError) as e:
                    if _admitted_nothing(f):
                        o.revoked = "nothing to revoke, coordination having admitted nothing on it"
                    elif ended_there := _nothing_live(f, e):
                        o.revoked = ended_there
                    else:
                        o.refused = e
                        if keep_unrevoked:
                            why = _unsettled(_read(f))
                            o.kept = f"{why}, so its admission is not known ended: {e}" if why else f"not revoked on coordination: {e}"
                            continue
            try:
                f.unlink(missing_ok=True)
                o.removed = True
            except OSError as e:
                o.kept = f"not removed: {e}"
        return ended
    finally:
        holding.__exit__(None, None, None)


def _admitted_nothing(f: Path) -> bool:
    """Whether the exchange at `f` holds no admission: no credential, and never sent (no key), or its
    first send refused by Go by name, which only the send that met that refusal records
    (`admitted_nothing`). One sent and unanswered may have been issued one, and so may one whose
    replay was refused (`unanswered`), or one refused with nothing to say it was the first send, as
    every refusal written before the mark."""
    d = _read(f)
    return bool(d and d.get("secret") and not d.get("credential") and not d.get("pending") and not d.get("unanswered")
                and (not d.get("refused") or d.get("admitted_nothing")))


def _unsettled(d: dict | None) -> str | None:
    """Why the record `d` may stand for a credential coordination issued that it does not hold: a send
    unanswered, or a replay refused (`unanswered`); or an exchange refused with nothing to show it
    was the first send. None when neither. The machine keeper's `unsettled`."""
    if not d:
        return None
    if d.get("pending") or d.get("unanswered"):
        return "an exchange or renewal whose answer was lost may have issued a credential this file does not hold"
    if d.get("secret") and not d.get("credential") and d.get("refused") and not d.get("admitted_nothing"):
        return ("an exchange was refused, and nothing it records shows that refusal met its first send: an earlier "
                "one may have issued a credential this file does not hold")
    return None


# Coordination's renewal grace (admission.RenewalGrace): past it, its locator finds the credential no
# longer, so nothing can renew or revoke it.
RENEWAL_GRACE = 7 * 24 * 3600
# The checks that name a binding itself dead, superseded or revoked (the machine keeper's `dead`).
DEAD_BINDING = ("binding-lifecycle-mismatch", "binding-revoked")


def _nothing_live(f: Path, e: NoCredential | OSError | None = None) -> str | None:
    """Why the enrolment at `f` holds nothing live on coordination, so nothing is left to revoke: a
    console enrolment from before it, which it never issued; a credential past its renewal grace; one
    whose binding it named dead; or, from its answer `e` to the revocation, one its locator finds no
    longer. None when it may hold one."""
    if isinstance(e, NoCredential):
        # A send whose answer was lost may have issued a successor the locator does not name.
        if (e.status == 401 and e.code == "machine-revocation-token-locator-read"
                and not (_read(f) or {}).get("unanswered")):
            return "nothing to revoke, coordination finding the credential no longer"
        if e.code in DEAD_BINDING:
            return f"nothing to revoke, coordination naming its binding dead ({e.code})"
        return None
    d = _read(f)
    if not d:
        return None
    if not d.get("native"):
        return "nothing to revoke, a console enrolment coordination never issued"
    exp = d.get("exp")
    if (d.get("credential") and not d.get("pending") and not d.get("unanswered") and isinstance(exp, (int, float))
            and exp + RENEWAL_GRACE <= time.time()):
        return "nothing to revoke, the credential past coordination's renewal grace"
    refused = str(d.get("refused") or "")
    if d.get("credential") and any(check in refused for check in DEAD_BINDING):
        return "nothing to revoke, coordination having named its binding dead when it refused the renewal"
    return None


def entry_for(url: str) -> Path | None:
    path = urllib.parse.urlsplit(url).path
    decoded = urllib.parse.unquote(path)
    if "%2f" in path.lower() or "%5c" in path.lower() or any(part in (".", "..") for part in decoded.split("/")):
        return None
    import sys
    enroll_dir = str(Path(__file__).resolve().parent / "enroll")
    if enroll_dir not in sys.path:
        sys.path.insert(0, enroll_dir)
    from door import split
    files = sorted(home().glob("*.json")) if home().is_dir() else []

    def doors(former: bool):
        for p in files:
            d = _read(p)
            if d is None or not isinstance(d.get("door"), str):
                continue
            for door in (former_doors(d) if former else [d["door"].rstrip("/")]):
                yield p, door

    # A door a move left keeps the lineage it carried for a stream still addressed there, never
    # ahead of an enrolment the door itself holds: those are read only when no enrolment matches.
    for p, door in itertools.chain(doors(False), doors(True)):
        if not (url == door or url.startswith(door + "/")):
            continue
        root, workspace = split(door)
        root_path = urllib.parse.urlsplit(root).path
        if workspace is None and any(decoded == f"{root_path}/{namespace}" or decoded.startswith(f"{root_path}/{namespace}/")
                                     for namespace in ("t",)):
            continue
        # A workspace's address under a bare door is that workspace's.
        under = decoded[len(root_path):].split("/")
        if workspace is None and len(under) >= 3 and split(f"{root}/{under[1]}/{under[2]}")[1] is not None:
            continue
        return p
    return None


def _origin(url: str) -> tuple[str, str]:
    parts = urllib.parse.urlsplit(url)
    return parts.scheme.lower(), parts.netloc.lower()


def _workspace_door(url: object) -> str | None:
    """`url` without a trailing slash when it is a workspace's door, else None."""
    if not isinstance(url, str) or not url:
        return None
    import sys
    enroll_dir = str(Path(__file__).resolve().parent / "enroll")
    if enroll_dir not in sys.path:
        sys.path.insert(0, enroll_dir)
    from door import split
    try:
        _origin(url)
        return url.rstrip("/") if split(url.rstrip("/"))[1] is not None else None
    except (ValueError, SystemExit):
        return None


def history(d: dict) -> tuple[list[str], int]:
    """The doors a move carried this lineage from, oldest first, and how many of its recorded former
    doors are not workspace doors at all. A move changes a door's path alone, so a recorded door on
    another origin than the lineage's own is none of them; one bad entry is skipped, never taken as
    the whole history's answer."""
    door = _workspace_door(d.get("door"))
    if door is None:
        return [], 0
    named, malformed = [], 0
    if isinstance(d.get("formerly"), list):
        named = list(d["formerly"])
    elif "formerly" in d:
        malformed += 1
    if "moved_from" in d:
        named.append(d["moved_from"])
    out: list[str] = []
    for w in named:
        was = _workspace_door(w)
        if was is None:
            malformed += 1
        elif _origin(was) == _origin(door) and out[-1:] != [was]:
            out.append(was)
    return out, malformed


def former_doors(d: dict) -> list[str]:
    """The doors a move carried this lineage from, oldest first (`history`)."""
    return history(d)[0]


def transport_for_url(url: str) -> str:
    entry = entry_for(url)
    held = _read(entry) if entry is not None else None
    if held is None:
        raise NoCredential('report transport registration unavailable')
    return 'native' if held.get('native') else 'legacy'


def post(console: str, path: str, body: dict, timeout: float = 10.0) -> dict:
    """A JSON POST to the console on a secret alone, as the exchange and a review host's listing
    make it. `NoCredential` on any refusal or silence."""
    req = urllib.request.Request(f"{console.rstrip('/')}{path}", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    # The door's opener, which never takes a proxy: a system proxy drops TLS to the console and
    # the exchange then reads as no usable credential. Not `keyset`'s copy: the door scripts run
    # on the system Python, which has no `jwt`.
    import sys
    enroll_dir = str(Path(__file__).resolve().parent / "enroll")
    if enroll_dir not in sys.path:
        sys.path.insert(0, enroll_dir)
    from door import USER_AGENT, open_direct
    req.add_header("User-Agent", USER_AGENT)
    try:
        with open_direct(req, timeout) as r:
            got = json.loads(r.read())
    except urllib.error.HTTPError as e:
        why = e.read().decode(errors="replace")[:200]
        raise NoCredential(f"the console refused {path} ({e.code}): {why}", e.code)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise NoCredential(f"the console did not answer {path}: {e}")
    if not isinstance(got, dict):
        raise NoCredential(f"the console's answer to {path} is not an object")
    return got


def hardware_identity() -> str:
    """Read the same fingerprint before sign-in that approval and exchange will need."""
    import hardware
    try:
        return hardware.fingerprint()
    except hardware.Unreadable as e:
        raise NoCredential(f"this machine's hardware identity cannot be read: {e}")


def _exchange(d: dict, os_node: str, timeout: float = 10.0) -> dict:
    # Read on this machine, never carried in the file, so a copied file states other hardware.
    body = {"secret": d["secret"], "os_node": os_node, "hardware": hardware_identity()}
    if d.get("cluster"):
        # A review host's secret is its team's, so it names the cluster it asks for (doc 136 §3).
        body["cluster"] = d["cluster"]
    got = post(d["console"], "/api/agents/credential", body, timeout)
    if not isinstance(got.get("credential"), str):
        raise NoCredential("the console's answer carried no credential")
    return got


def _own_os_node() -> str:
    import runtime_id
    return runtime_id.node_id() or ""


def current(p: Path, clock=time.time) -> str:
    """A credential with a third of its life left, renewing it if not. A renewal that fails
    keeps the one held until it expires; past that, `NoCredential`."""
    d = _read(p)
    if d is None:
        raise NoCredential(f"{p} is not an enrolment")
    if d.get("native"):
        return _native_current(p, d, clock)
    if _fresh(d, clock):
        return d["credential"]
    with locked(p):
        d = _held(p)                 # another process may have renewed or moved it while this one waited
        if _fresh(d, clock):
            return d["credential"]
        os_node = _own_os_node()
        if d.get("os_node") and os_node != d["os_node"]:
            # `runtime_id` mints a new one if its file is lost, and a credential still naming the
            # old one would split this machine's census from its observations (doc 85 §3).
            raise NoCredential(f"this OS user's node is {os_node or 'unreadable'}, and the enrolment "
                               f"is bound to {d['os_node']}: enrol again", code=ENROL_AGAIN)
        try:
            got = _exchange(d, os_node)
        except NoCredential:
            if d.get("credential") and d.get("exp", 0) > clock():
                return d["credential"]
            raise
        claims = _claims(got["credential"])
        d.update(credential=got["credential"], exp=claims.get("exp"), iat=claims.get("iat"),
                 machine=got.get("machine") or d.get("machine"), os_node=got.get("os_node") or os_node)
        _write(p, d)
        return d["credential"]


def _claims(token: str) -> dict:
    """The credential's own times, read unverified: the door verifies it, and this side only
    needs to know when to renew. Taken from the token so a skewed clock here cannot stretch it."""
    import base64
    try:
        body = token.split(".")[1]
        c = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (IndexError, ValueError):
        raise NoCredential("the console's credential is not a JWT")
    if not isinstance(c, dict) or not isinstance(c.get("exp"), (int, float)) or not isinstance(c.get("iat"), (int, float)):
        raise NoCredential("the console's credential carries no times")
    return c


def lifetime(token: str) -> float:
    """How long a credential is issued for, from its own times: renewed with a third of it left. A
    native credential is opaque, so its times are the ones Go answered with, kept beside it."""
    try:
        c = _claims(token)
    except NoCredential:
        for f in home().glob("*.json") if home().is_dir() else ():
            d = _read(f)
            if d and d.get("native") and d.get("credential") == token and isinstance(d.get("exp"), int) and isinstance(d.get("iat"), int):
                return d["exp"] - d["iat"]
        raise
    return c["exp"] - c["iat"]


def _fresh(d: dict, clock) -> bool:
    exp, iat = d.get("exp"), d.get("iat")
    if not d.get("credential") or not isinstance(exp, (int, float)) or not isinstance(iat, (int, float)):
        return False
    left = exp - clock()
    return left > 0 and left > (exp - iat) / 3


def for_url(url: str) -> str | None:
    """The credential to present to this URL, or None when this OS user holds no enrolment for
    it — the door then judges the request as it always has. A sandboxed launch's session holds
    none, and is refused rather than sent bare: its door requests go through its agent (#10265)."""
    if bearer_file.launched():
        raise NoCredential(f"{url}: a sandboxed launch's session holds no machine credential; its "
                           "agent relays its own session's requests")
    p = entry_for(url)
    return current(p) if p is not None else None


def enrol(door: str, console: str, secret: str, cluster: str | None = None) -> dict:
    """Store an enrolment and make its first exchange, which binds this OS user and the machine
    its hardware resolves to."""
    p = path_for(door)
    d = {"door": door.rstrip("/"), "console": console.rstrip("/"), "secret": secret}
    if cluster:
        d["cluster"] = cluster
    _write(p, d)
    try:
        current(p)
    except NoCredential:
        p.unlink(missing_ok=True)
        raise
    return _read(p) or d


try:
    import httpx

    class Auth(httpx.Auth):
        """Present this OS user's credential on every request the agent makes to its door."""

        def sync_auth_flow(self, request):
            token = for_url(str(request.url))
            if token:
                request.headers[HEADER] = token
            yield request

        async def async_auth_flow(self, request):
            import asyncio
            # Off the loop: a renewal is a file lock and a request to the console.
            token = await asyncio.to_thread(for_url, str(request.url))
            if token:
                request.headers[HEADER] = token
            yield request
except ImportError:    # the door scripts run on the system Python, which has no httpx
    pass


# ---- Go's native lifecycle (go-dc2-onboarding-design.md §5) -------------------------------------
# A machine is approved by a person (here, the install engine on that person's terminal session),
# exchanges the approval's one-time secret for its own credential, and renews that credential
# from `renew_at`. An exchange or renewal carries an idempotency key written to the file before it
# is sent, so a retry after a lost answer is replayed by Go rather than minting twice.

def _native_post(origin: str, path: str, body: dict, headers: dict, timeout: float = 10.0) -> tuple[int, dict]:
    """A JSON POST to Go; the status and object for a 200 or 202, `NoCredential` naming Go's own
    check for a refusal, and its silence for none."""
    import sys
    enroll_dir = str(Path(__file__).resolve().parent / "enroll")
    if enroll_dir not in sys.path:
        sys.path.insert(0, enroll_dir)
    from door import USER_AGENT, open_direct
    req = urllib.request.Request(f"{origin.rstrip('/')}{path}", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": USER_AGENT, **headers})
    try:
        with open_direct(req, timeout) as r:
            status, got = r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            named = json.loads(e.read()).get("code") or ""
        except ValueError:
            named = ""
        raise NoCredential(f"coordination refused {path} ({e.code}): {named or f'status-{e.code}'}", e.code, named)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise NoCredential(f"coordination did not answer {path}: {e}")
    if not isinstance(got, dict):
        raise NoCredential(f"coordination's answer to {path} is not an object")
    return status, got


def _holder() -> dict:
    return {"hardware": hardware_identity(), "os_node": _own_os_node()}


def routes(door: str) -> str:
    """The path a door's workspace routes are under, which is the door's own: its address,
    `/<team>/<workspace>`. The credential's `workspace` field is never what a route is built from
    (go-alias-removal-design.md D8)."""
    return urllib.parse.urlsplit(door.rstrip("/")).path


def approve(origin: str, door: str, terminal_token: str, key: str, profile: str = "worker", reach: str = "workspace") -> dict:
    """This machine's approval to the workspace `door` opens, asked on the person's terminal
    session: its `approval_id` and one-time `secret`, which `enrol_native` exchanges. `key` makes a
    retry the same approval."""
    body = {**_holder(), "profile": profile, "reach": reach}
    _, got = _native_post(origin, f"{routes(door)}/api/v1/device-approvals", body,
                          {"Authorization": f"Bearer {terminal_token}", "Idempotency-Key": key})
    if not isinstance(got.get("secret"), str) or not got["secret"]:
        raise NoCredential("coordination's approval carried no secret")
    return got


def enrol_native(door: str, origin: str, workspace: str, secret: str) -> dict:
    """Store a native enrolment and make its exchange, which binds this machine's hardware and
    OS user. An earlier exchange whose answer was lost is resumed on its own key first: Go may
    have spent that approval on it, and only that key recovers what it issued. The exchange is
    made apart from the enrolment (`exchanging`), which keeps the credential it would replace
    until the exchange succeeds: one refused leaves it as it was, and one unanswered is kept apart
    to be resumed."""
    p, q = path_for(door), exchanging(path_for(door))
    # Under the door's lock throughout, so no other writer replaces the enrolment between this
    # reading it and writing it.
    with locked(p):
        if (tag := enrolment_tag(p)) is not None:
            raise RefusedHere(f"{p} is the enrolment {tag}, made by a placement of this machine, which an "
                               "install never writes over: take the machine back from that workspace first")
        # An exchange answered whose publication was cut short is settled, never written over: what
        # it holds was issued to this machine.
        answered = _read(q)
        if (answered and answered.get("native") and str(answered.get("door", "")).rstrip("/") == door.rstrip("/")
                and answered.get("credential") and not answered.get("secret")):
            return _settle(q, p, workspace, recovered=True)
        # An exchange left unanswered, kept apart or, written before it was, in the enrolment itself.
        # Resumed whatever workspace identity it was written with: one written before the alias cut
        # names the alias, and the exchange is the door's alone.
        for f in (q, p):
            held = _read(f)
            if not (held and held.get("native") and str(held.get("door", "")).rstrip("/") == door.rstrip("/")
                    and held.get("secret") and not held.get("credential")):
                continue
            # One whose first send Go refused by name issued nothing and is never asked again, so the
            # new approval is what is exchanged. One refused otherwise may hold what a lost answer
            # issued, which an exchange over it would orphan.
            if held.get("refused"):
                if not _admitted_nothing(f):
                    raise RefusedHere(f"{f}: {_unsettled(held)}; end this machine's admission from the desk, "
                                      "remove it by hand, and enrol again")
                f.unlink(missing_ok=True)
                continue
            replay = bool(held.get("pending"))
            try:
                current(f)
            except NoCredential as e:
                if not _refused(e):
                    raise
                if replay:
                    raise RefusedHere(f"{f}: {e}, refusing the replay of an exchange whose answer was lost, which "
                                      "may have issued a credential this file does not hold; end this machine's "
                                      "admission from the desk, remove it by hand, and enrol again") from e
                if f == q:
                    q.unlink(missing_ok=True)
            else:
                return _settle(f, p, workspace)
        _write(q, {"door": door.rstrip("/"), "origin": origin.rstrip("/"), "workspace": workspace, "secret": secret, "native": 1})
        try:
            current(q)
        except NoCredential as e:
            # Unanswered or failed in Go, the exchange may have been spent: keep its secret and key for the next run.
            if _refused(e):
                q.unlink(missing_ok=True)
            raise
        return _settle(q, p, workspace)


def _settle(f: Path, p: Path, workspace: str, recovered: bool = False) -> dict:
    """The exchange at `f`, answered, made the enrolment at `p`, naming `workspace` and marked with
    the credential it was issued as, then let go. One `recovered` from a publication cut short is
    let go where the enrolment was made of it already, the same credential or one marked with it;
    where the enrolment holds another credential no mark tells apart, both are kept and refused."""
    d = _held(f)
    if d.get("workspace") != workspace:
        d = {**d, "workspace": workspace}
    if f == p:
        _write(p, d)
        return _read(p) or {}
    issued = d.get("credential_id")
    if recovered and (now := _read(p) or {}).get("credential"):
        if now["credential"] == d.get("credential") or (issued and now.get("exchanged") == issued):
            f.unlink(missing_ok=True)
            return now
        if not (issued and now.get("exchanged")):
            raise RefusedHere(f"{f} holds an exchange coordination answered, and {p} another credential, and "
                               "neither says whether one was made of the other, so both are kept: end this "
                               "machine's admission from the desk, remove both by hand, and enrol again")
    _write(p, {**d, "exchanged": issued} if issued else d)
    f.unlink(missing_ok=True)
    return _read(p) or {}


def _refused(e: NoCredential) -> bool:
    """Go judged the request and refused it. Its 5xx is not that: Go commits an issuance before
    answering it, so the approval may be spent."""
    return e.status is not None and e.status < 500


def _final(e: NoCredential) -> bool:
    """A refusal Go named and will give again to the same request: a binding it no longer renews, a
    revoked one. A timeout or a pace is not, nor a status nothing named."""
    return _refused(e) and bool(e.code) and e.status not in (408, 429)


def _native_report(p: Path, d: dict, why: str) -> None:
    """A renewal that did not renew while the held credential stands, said once per reason on
    stderr, which the agent's log keeps (C5): the caller is handed the credential, not the reason."""
    if d.get("renewal") != why:
        import sys
        d["renewal"] = why
        _write(p, d)
        print(f"credential for {d['workspace']}: {why}", file=sys.stderr, flush=True)


def _native_fresh(d: dict, clock) -> bool:
    now = clock()
    return bool(d.get("credential")) and now < d.get("exp", 0) and now < max(d.get("renew_at", 0), d.get("recheck_at", 0))


def _native_current(p: Path, d: dict, clock) -> str:
    if _native_fresh(d, clock):
        return d["credential"]
    with locked(p):
        d = _held(p)
        if _native_fresh(d, clock):
            return d["credential"]
        # A renewal Go refused by name is not asked again: the same request has the same answer, and
        # asking at every backoff only repeated it in the log for days (#6773).
        if d.get("refused"):
            if d.get("credential") and d.get("exp", 0) > clock():
                return d["credential"]
            raise NoCredential(f"{d['refused']}; its renewal stopped there: enrol this machine on the workspace again",
                               code=ENROL_AGAIN)
        exchanging = not d.get("credential")
        # A renewal states no hardware, so it measures none (doc 143 §4): the credential it carries
        # names the machine already, and the anchor is asked only where its answer is stated, at the
        # exchange — a measurement a cage's own network namespace cannot make of a placeholder
        # board's ports, where the host's PCI ports are invisible to the ioctl that reads them (#9210).
        holder = _holder() if exchanging else {"os_node": _own_os_node()}
        if d.get("os_node") and holder["os_node"] != d["os_node"]:
            raise NoCredential(f"this OS user's node is {holder['os_node'] or 'unreadable'}, and the enrolment "
                               f"is bound to {d['os_node']}: enrol again", code=ENROL_AGAIN)
        replay = bool(d.get("pending"))
        if not replay:
            import uuid
            d["pending"] = str(uuid.uuid4())
            _write(p, d)
        path = f"{routes(d['door'])}/api/v1/" + ("device-exchanges" if exchanging else "machine-renewals")
        try:
            status, got = _native_post(d["origin"], path, holder if exchanging else {},
                                       {HEADER: d["secret"] if exchanging else d["credential"], "Idempotency-Key": d["pending"]})
        except NoCredential as e:
            if _final(e):
                import sys
                d["refused"] = str(e)
                if replay:
                    # The replay's answer, not the lost first send's (the machine keeper's `unanswered`).
                    d["unanswered"] = d.pop("pending")
                else:
                    d.pop("pending", None)
                    if exchanging:
                        # Its only send refused: nothing was issued on it, which only this send can know.
                        d["admitted_nothing"] = 1
                _write(p, d)
                print(f"credential for {d['workspace']}: {e}; it will not be asked again, so enrol this machine on the "
                      "workspace again", file=sys.stderr, flush=True)
            elif d.get("credential") and d.get("exp", 0) > clock():
                _native_report(p, d, f"not renewed, holding the credential until {d['exp']}: {e}")
            if d.get("credential") and d.get("exp", 0) > clock():
                return d["credential"]
            raise
        if status == 202:
            # Not due yet: Go names when to ask again, and the credential held stands until then.
            d["recheck_at"] = got.get("recheck_at", 0)
            d.pop("pending", None)
            _write(p, d)
            if d.get("credential") and d.get("exp", 0) > clock():
                _native_report(p, d, f"renewal deferred by coordination ({got.get('reason') or 'no reason given'}) "
                                     f"until {d['recheck_at']}")
                return d["credential"]
            until = d["recheck_at"]
            when = f" until {time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(until))}" if isinstance(until, int) and until else ""
            raise NoCredential("coordination deferred the renewal of a credential that has expired "
                               f"({got.get('reason') or 'no reason given'}){when}")
        if not isinstance(got.get("credential"), str) or not isinstance(got.get("exp"), int) or not isinstance(got.get("renew_at"), int):
            raise NoCredential(f"coordination's answer to {path} carried no credential and times")
        d.update(credential=got["credential"], credential_id=got.get("credential_id"), iat=got.get("iat"), exp=got["exp"],
                 renew_at=got["renew_at"], machine=got.get("machine") or d.get("machine"), os_node=got.get("os_node") or holder["os_node"])
        for spent in ("secret", "pending", "recheck_at", "renewal"):
            d.pop(spent, None)
        _write(p, d)
        return d["credential"]


def revoke_native(p: Path) -> str | None:
    """End on coordination the admission the native enrolment at `p` holds, asked on its own
    credential (#10135): Go ends that credential and the login's renewable chain, and names no other.
    Says what happened, for the caller to say; None when no file is at `p`. `NoCredential` when Go
    refused it or did not answer, or the file there holds no native credential to ask with."""
    if not p.exists():
        return None
    # The recovery, the revocation and the read between them under the door's lock, so nothing
    # another writer leaves comes between them.
    with locked(p):
        try:
            p.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as e:
            raise NoCredential(f"{p} could not be read ({e})", code="enrolment-unreadable")
        d = _read(p)
        if d is None:
            raise NoCredential(f"{p} is not a readable enrolment", code="enrolment-unreadable")
        if d.get("native") and d.get("pending"):
            # An exchange or renewal was sent and its answer lost: Go may have issued a successor this
            # file does not hold, which a revocation on the held credential would leave live. Its key
            # recovers what Go issued, as the next renewal would.
            current(p)
            if (_read(p) or {}).get("pending"):
                raise NoCredential("an exchange or renewal it sent is still unanswered, so the credential "
                                   "coordination holds current for it is not known here")
        d = _held(p)
        if not d.get("native") or not d.get("credential"):
            raise NoCredential("the enrolment held here has no native credential to revoke itself with",
                               code="enrolment-uncredentialed")
        if not all(isinstance(d.get(k), str) for k in ("origin", "door", "credential")):
            raise NoCredential(f"{p} is not a readable enrolment", code="enrolment-unreadable")
        import uuid
        try:
            _, got = _native_post(d["origin"], f"{routes(d['door'])}/api/v1/machine-revocations", {},
                                  {HEADER: d["credential"], "Idempotency-Key": str(uuid.uuid4())})
        except NoCredential as e:
            # Revoked already: an earlier revocation whose answer was lost, or a member's.
            if e.code == "machine-revocation-credential-ended":
                return "already revoked on coordination"
            raise
    if got.get("status") != "revoked":
        raise NoCredential(f"coordination's answer to the revocation did not say it revoked: {got}")
    return "revoked on coordination"


def _sweep_superseded(files: list[Path], failures: dict, clock, say) -> None:
    """Remove an enrolment whose renewal Go refused by name while another, at another door, holds a
    live credential for the same workspace on the same origin: the copy an alias's door rewrite or
    a renamed team or workspace left behind, whose binding the live copy's renewal superseded
    (#6773). One with no live copy is kept: its refusal is the only word that it must enrol again."""
    held = {p: d for p in files if (d := _read(p))}
    live = {(d.get("origin"), d.get("workspace")): d.get("door") for d in held.values()
            if d.get("native") and not d.get("refused") and d.get("credential") and d.get("exp", 0) > clock()}
    for p, d in held.items():
        at = live.get((d.get("origin"), d.get("workspace")))
        if not d.get("refused") or not at or str(at).rstrip("/") == str(d.get("door", "")).rstrip("/"):
            continue
        try:
            with locked(p):
                # Read again under the lock: an enrolment written since is its writer's, and a live
                # copy read before may have gone.
                now, copy = _read(p), _read(path_for(at))
                if (not now or not now.get("refused") or now.get("door") != d.get("door")
                        or (now.get("origin"), now.get("workspace")) != (d.get("origin"), d.get("workspace"))
                        or not copy or copy.get("refused") or not copy.get("credential") or copy.get("exp", 0) <= clock()
                        or (copy.get("origin"), copy.get("workspace")) != (d.get("origin"), d.get("workspace"))):
                    continue
                p.unlink(missing_ok=True)
        except (OSError, NoCredential) as e:
            if say:
                say(f"credential for {d.get('workspace')} at {d.get('door')}: refused and superseded by {at}, but not removed: {e}")
            continue
        failures.pop(p, None)
        if say:
            say(f"credential for {d.get('workspace')} at {d.get('door')} removed: refused, and {at} holds the workspace's live credential")


RENEW_POLL = 60.0
RENEW_BACKOFF = (30.0, 900.0)


def renew_native(failures: dict, clock=time.time, say=None) -> float:
    """Renew each of this OS user's native credentials that is due, whether or not anything asks for
    it, and return the seconds until the next look. Go renews one up to its grace past expiry
    (go-unit7-enrolment-design.md §4), so a machine woken from sleep renews here within a poll. One
    that did not renew is tried again after a backoff doubling from 30 s to 15 min, kept per
    enrolment in `failures`. The poll is short because a sleeping Mac's timers stop with it."""
    wait = RENEW_POLL
    files = sorted(home().glob("*.json")) if home().is_dir() else []
    _sweep_superseded(files, failures, clock, say)
    for p in files:
        d = _read(p)
        if not d or not d.get("native") or not d.get("credential") or _native_fresh(d, clock) or d.get("refused"):
            failures.pop(p, None)
            continue
        tried, retry_at = failures.get(p, (0, 0.0))
        if clock() < retry_at:
            wait = min(wait, retry_at - clock())
            continue
        try:
            current(p, clock)
        except NoCredential as e:
            # A refusal by name was told where it was kept.
            if say and not (_read(p) or {}).get("refused"):
                say(f"credential for {d.get('workspace')}: not renewed: {e}")
        if _native_fresh(_read(p) or d, clock):
            failures.pop(p, None)
            continue
        delay = min(RENEW_BACKOFF[1], RENEW_BACKOFF[0] * 2 ** tried)
        failures[p] = (tried + 1, clock() + delay)
        wait = min(wait, delay)
    return max(1.0, wait)
