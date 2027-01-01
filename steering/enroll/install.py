#!/usr/bin/env python3
"""`/2mw2lt:install`'s engine (doc 129): a repository becomes a working, observed workspace.

    install.py [workspace] [invite-code] [--codex] [--team <team>] [--gh-account <login>] [--login <login>]
               [--door <door>] [--tracks] [--clone <owner>/<repo>]
                                        --clone makes the checkout first, at the workspace path
                                        or ./<repo>;
                                        install, or resume one half done, for every harness;
                                        --codex is still taken and changes nothing;
                                        --tracks asks the skill to draft the workspace's lanes
                                        after the run, on a finished install as on a first one:
                                        without it install asks for none (doc 174);
                                        --team names the team when the person may install in
                                        several, a new team of their own among them,
                                        by its address or its id;
                                        --gh-account names the workspace's GitHub login when
                                        several signed-in logins can read the repository;
                                        --login names the GitHub account to sign in as, when it
                                        is not the workspace's; --move-root moves this machine's
                                        served root for the repository to this checkout even with
                                        sessions live in the one it serves now, which the move
                                        strands; --door admits only to the workspace that door
                                        names, never another or a new one
    install.py <folder> [--with <owner>/<repo>]... [--skip <owner>/<repo>]... [--name <name>] [--charter <owner>/<repo>]
                                        a folder of repositories becomes one workspace of them
                                        (install_folder.py): --with takes in a fork, an archived
                                        repository or one left out before; --skip leaves one out;
                                        --name names the workspace, the folder's name otherwise;
                                        --charter names the repository its lanes are read from
    install.py --machine-only <owner>/<repo> [invite-code] [--team <team>] [--login <login>] [--door <door>]
                                        install this login as a fleet machine's service user
                                        (doc 209): no GitHub login and no checkout are read; an
                                        empty served root under this home names the repository,
                                        and every launch runs sandboxed
    install.py lanes [workspace] [--merge] [--gh-account <login>]
                                        the open lanes pull request and how it would merge;
                                        --merge merges it as the workspace's login, then waits
                                        for the daemon to sync the merged lanes
    install.py desk [workspace]         open the installed workspace's desk in this machine's
                                        browser, or say why it did not
    install.py uninstall [workspace]    remove what an install added here: leaving a workspace's
                                        machine is this alone, and the workspace keeps serving
                                        its other machines
    install.py uninstall --machine      and take this machine's agent down with it: its jobs,
                                        release root, state, logs, proxies, served roots and
                                        ~/.config/2mw2lt — the one act for a machine whose last
                                        workspace this is
    install.py create <team>/<workspace>
                                        create the workspace at that address on the platform,
                                        joining no machine — `install` in its repository joins one
    install.py delete <team>/<workspace>
                                        have the platform retire the workspace at that address, for
                                        every machine, its state kept (#3742)
    install.py delete <team>            retires nothing: names the desk's Team settings, where
                                        only the team's owner retires it

The person acts only where a grant is theirs to give: signing in, and giving the App
the repository. For each it prints the page, opens it, and waits.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
import python_floor  # noqa: E402

python_floor.require()

import asyncio
import base64
import contextlib
import fcntl
import contextvars
import dataclasses
import datetime
import getpass
import hashlib
import http.client
import json
import os
import platform
import pwd
import queue
import re
import shutil
import signal
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser

sleep = time.sleep

HERE = Path(__file__).resolve().parent
STEERING = HERE.parent
sys.path.insert(0, str(STEERING))
sys.path.insert(0, str(HERE))

import agentjob  # noqa: E402
import contract  # noqa: E402
import credential  # noqa: E402
import door as door_mod  # noqa: E402
import envfile  # noqa: E402
import machine_workspaces  # noqa: E402
import checkout_binding  # noqa: E402
import local_workspace  # noqa: E402
import spool  # noqa: E402
import tracksdoc  # noqa: E402
import ghauth  # noqa: E402
import selfupdate  # noqa: E402
import verb_help  # noqa: E402
from local_workspace import (DEFAULT_AGENT_PORT, LOCAL_READ_SECONDS, LocalReadTimeout, common_root,  # noqa: E402
                             folder_root, github_slug, local_read, origin_slug, origin_url, placed_served, UntrustedFolder,
                             write_agent_port)

CLIENT = "2mw2lt-install"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
DEFAULT_TRACKS = tracksdoc.DEFAULT_SOURCE
POLL = 5.0
GRANT = 900.0  # how long the person may take to connect the App before the run stops to resume
SAID = 1.0  # how long the work between two lines must take before a step's line says it


class Stop(SystemExit):
    """A step that cannot go on, and what the person does about it."""


_at = ""  # the step last shown, which a stop names
_service = False  # this run installs a fleet machine's service user, which has no browser (doc 209)
_at_line = time.monotonic()  # when the previous line was said, which a slow step's line names


def say(step: str, text: str) -> None:
    """One line of the transcript. A line opening a step says how long the work since the previous
    line took, once that is at least `SAID`: the work between lines is that step's. A continuation
    line (blank step) never does — the waits it belongs to carry their own elapsed."""
    global _at, _at_line
    now = time.monotonic()
    if step:
        _at = step
        if now - _at_line >= SAID:
            text += f" ({elapsed(now - _at_line)})"
    _at_line = now
    print(f"{step:<10}  {text}", flush=True)


def platform_url() -> str:
    """The console this plugin serves; a workspace's door is `<console url>/<team>/<workspace>`."""
    named = os.environ.get("STEERING_PLATFORM", "").split()
    if named:
        return named[0].rstrip("/")
    return "https://console.2mw2lt.com"


# --- HTTP, with the agent's own opener: no proxy, no redirect, a user agent Cloudflare admits

TRANSIENT = frozenset({502, 503, 504})  # a gateway's answer while what is behind it restarts
# Coordination's 503s for an outage that passes, unlike its capacity deferral or a missing
# configuration, which waiting does not mend.
PASSING = frozenset({"verifier-unavailable", "authority-elapsed", "deadline", "identity-stale", "upstream"})
# Its 503s for a request it has too many of at once, whose `Retry-After` says when to ask again.
BUSY = frozenset({"in-flight-total", "in-flight-credential"})


class Unanswered(Exception):
    """The console or a door did not answer, or a gateway answered for it: worth asking again."""

    def __init__(self, reason: str, after: float | None = None, limited: bool = False, status: int | None = None):
        super().__init__(reason)
        self.after = after
        self.limited = limited  # it did answer: a rate limit asking for a pause (#6457)
        self.status = status  # what it answered, None when nothing did


def _who(url: str) -> str:
    return "the console" if url.startswith(f"{platform_url()}/api/") else "the workspace's door"


def _origin(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _reason(e: BaseException) -> str:
    r = getattr(e, "reason", e)
    if isinstance(r, (TimeoutError, socket.timeout)):
        return "timeout"
    return str(getattr(r, "strerror", None) or r) or type(r).__name__


def _retry_after(headers) -> float | None:
    try:
        # Better Auth's limiter names its pause X-Retry-After.
        after = headers.get("Retry-After") or headers.get("X-Retry-After") if headers is not None else None
        return max(0.0, float(after)) if after is not None else None
    except (TypeError, ValueError):
        return None


def ask(method: str, url: str, body: dict | None = None, token: str | None = None,
        timeout: float = 60, key: str | None = None) -> tuple[int, dict]:
    """One request and its answer; `Unanswered` when nothing answered or a gateway answered. `key`
    is coordination's Idempotency-Key, which makes a retry the same request."""
    req = urllib.request.Request(url, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    if key:
        req.add_header("Idempotency-Key", key)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        # A terminal session is the request's one credential: coordination refuses a machine's agent
        # credential beside it as ambiguous, which `door.send` adds for any door this machine holds.
        if token:
            req.add_header("User-Agent", door_mod.USER_AGENT)
        with (door_mod.open_direct(req, timeout) if token else door_mod.send(req, timeout)) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        try:
            got = json.loads(e.read() or b"{}")
        except ValueError:
            got = {}
        # A gateway's 502-504 carries no reason of its own; the console's own refusal does.
        # Coordination's refusal names its check as `code`, a capacity deferral's 503 among them;
        # of those, only a passing outage is asked again.
        code = got.get("code") if isinstance(got, dict) else None
        if e.code == 429:
            raise Unanswered("429, too many requests", _retry_after(e.headers), limited=True, status=429) from None
        if e.code == 503 and code in BUSY:
            raise Unanswered(str(code), _retry_after(e.headers), limited=True, status=503) from None
        if e.code in TRANSIENT and (code in PASSING or not (isinstance(got, dict) and (got.get("error") or code))):
            detail = got.get("detail") if isinstance(got, dict) else None
            named = code or got.get("refused") if isinstance(got, dict) else None
            raise Unanswered(f"{named or e.code}{f': {detail}' if detail else ''}", _retry_after(e.headers),
                             status=e.code) from None
        return e.code, got if isinstance(got, dict) else {}
    except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as e:
        raise Unanswered(_reason(e)) from None
    except OSError as e:  # `door.send` refusing a credential it holds and cannot use
        raise Stop(f"{_who(url)} at {_origin(url)} was not asked: {e}; run install again to admit "
                   "this machine afresh") from None
    try:
        got = json.loads(raw or b"{}")
    except ValueError:
        got = None
    if not isinstance(got, dict):
        raise Stop(f"{_who(url)} at {_origin(url)} answered {status} with something that is not a JSON object; "
                   "run install again, or ask the operator if it repeats")
    return status, got


def call(method: str, url: str, body: dict | None = None, token: str | None = None,
         timeout: float = 60, key: str | None = None) -> tuple[int, dict]:
    """A request outside any wait: one that goes unanswered stops the run."""
    try:
        return ask(method, url, body, token, timeout, key)
    except Unanswered as e:
        raise _gave_up(url, e, e.after) from None


def _gave_up(url: str, e: Unanswered, pause: float | None) -> Stop:
    """Why a request is not asked again: a pause asked for and an answer given are said as
    themselves, and the network is named only where nothing answered."""
    said = f"{_who(url)} at {_origin(url)}"
    if e.limited:
        asked = f" of {pause:.0f}s" if pause else ""
        stop = Stop(f"{said} asked for a pause{asked} ({e}), longer than this run waits; run install again after it")
    elif e.status:
        stop = Stop(f"{said} answered {e.status} ({e}); run install again, or ask its operator if it repeats")
    else:
        stop = Stop(f"{said} did not answer ({e}); check the network, then run install again")
    stop.unanswered = e
    return stop


def waited(method: str, url: str, deadline: float, body: dict | None = None,
           token: str | None = None, key: str | None = None) -> tuple[int, dict]:
    """A request inside a wait: one that goes unanswered is asked again, with backoff, until
    `deadline`, and each retry is shown rather than ending the run."""
    delay = POLL
    while True:
        try:
            return ask(method, url, body, token, key=key)
        except Unanswered as e:
            pause = max(delay, e.after or 0)
            if time.monotonic() + pause > deadline:
                raise _gave_up(url, e, pause) from None
            if e.status and not e.limited:
                did = f"answered {e.status}" + ("" if str(e) == str(e.status) else f" ({e})")
            else:
                did = f"{'asked for a pause' if e.limited else 'did not answer'} ({e})"
            say("", f"{_who(url)} {did}; retrying")
            sleep(pause)
            delay = min(delay * 2, 60.0)


def unopened() -> str | None:
    """Why this run opens no browser, or None. Over SSH a browser opened here is the far machine's,
    signed in as whoever uses it, and the console binds the code to the first account that opens it
    (#6327). A service user's run opens none either: its approver signs in from their own desk."""
    if _service:
        return "this login is a service user, with no browser of its own"
    if any(os.environ.get(v) for v in ("SSH_CONNECTION", "SSH_TTY", "SSH_CLIENT")):
        return "this run is over SSH"
    if platform.system() not in ("Darwin", "Windows") and not os.environ.get("BROWSER") \
            and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return "this machine has no display"
    return None


def open_page(url: str) -> str | None:
    """The page in this machine's browser: None once it opened, otherwise why it did not. The caller
    prints the URL either way, and says it opened only on None (#11915). Off macOS it is xdg-open,
    never `webbrowser`'s console browsers, which would take the terminal this run prints into;
    `BROWSER` is the person's own choice, and Windows has no other."""
    if why := unopened():
        return why
    # Each failure says its own cause, and never an exception's text: a launcher's carries the
    # command, and the URL's fragment holds the refusal proof and any invitation code.
    system = platform.system()
    if os.environ.get("BROWSER") or system == "Windows":
        return browse(url, "the browser BROWSER names" if os.environ.get("BROWSER") else "Windows")
    opener = "open" if system == "Darwin" else "xdg-open"
    if opener == "xdg-open" and not shutil.which(opener):
        return "this machine has no xdg-open"
    try:
        done = subprocess.run([opener, url], capture_output=True, timeout=OPEN_WAIT)
    except subprocess.TimeoutExpired:
        return f"{opener} did not answer in {OPEN_WAIT:g}s"
    except OSError as e:
        return f"{opener} could not start ({e.strerror or type(e).__name__})"
    return None if done.returncode == 0 else f"{opener} exited {done.returncode}"


OPEN_WAIT = 10.0  # seconds a browser launcher has to answer before the URL is left to the person


def browse(url: str, who: str) -> str | None:
    """`webbrowser.open`, bounded: its generic launcher waits for the browser's process to exit, so a
    browser that stays open would hold the run. None once it opened, else why not."""
    answer: list = []

    def run() -> None:
        try:
            answer.append(None if webbrowser.open(url) else f"{who} did not open the page")
        except webbrowser.Error:
            answer.append(f"{who}: no runnable browser was found")
        except OSError as e:
            answer.append(f"{who} could not start ({e.strerror or type(e).__name__})")
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(OPEN_WAIT)
    return answer[0] if answer else f"{who} did not answer in {OPEN_WAIT:g}s"


# --- the steps

def repository(root: Path) -> str:
    repo = origin_slug(root)
    if not repo:
        raise Stop(f"{root} has no GitHub origin; add one (`git remote add origin …`) and run this again")
    return repo


# The filter of a checkout the product keeps (machine/internal/partial).
CLONE_FILTER = "blob:limit=256k"
GH_LOGIN = "gh auth login -h github.com -p https -w"
# A first clone or an LFS pull takes as long as the repository and the link make it.
TRANSFER_SECONDS = 3600


def _git(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, timeout=TRANSFER_SECONDS,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})})
    except subprocess.TimeoutExpired:
        raise Stop(f"git {' '.join(args[:3])} did not finish in {TRANSFER_SECONDS}s; run install again") from None
    except FileNotFoundError:
        raise Stop("git is not installed here; install it (on a Mac, `xcode-select --install`), "
                   "then run install again") from None


def _said(done: subprocess.CompletedProcess) -> str:
    lines = (done.stderr or done.stdout).strip().splitlines()
    return lines[-1] if lines else f"exit {done.returncode}"


def _gh_said(done: subprocess.CompletedProcess) -> str:
    """All gh said but its token lines: which account and which check is rarely the last line."""
    lines = [line.strip() for line in f"{done.stdout}\n{done.stderr}".splitlines()]
    return "; ".join(line for line in lines if line and "token:" not in line.lower()) or f"exit {done.returncode}"


def _sign_git_in() -> None:
    """Git reads GitHub as the login gh holds, for this clone and every fetch after it. Where it
    cannot be made to, the reason is said: the clone that follows may still read a public
    repository, or a sign-in git already holds."""
    for verb, remedy in (("status", f"only you can sign in: run `{GH_LOGIN}`"),
                         ("setup-git", "fix what gh says, then run install again")):
        args = ["gh", "auth", verb, "--hostname", "github.com"]
        try:
            # The active account alone: a stale second one fails `status` and blocks nothing.
            done = subprocess.run(args + ["--active"] * (verb == "status"), capture_output=True, text=True, timeout=30)
            if done.returncode and "unknown flag: --active" in done.stderr:  # a gh from before two accounts
                done = subprocess.run(args, capture_output=True, text=True, timeout=30)
        except FileNotFoundError:
            say("checkout", "gh is not installed, so git uses the sign-in it already holds, if any")
            return
        except subprocess.TimeoutExpired:
            say("checkout", f"`gh auth {verb}` did not answer in 30s, so git was not set up to use gh's "
                            "sign-in; run install again")
            return
        if done.returncode:
            say("checkout", f"`gh auth {verb}` failed: {_gh_said(done)}; {remedy}")
            return


def clone_checkout(repo: str, target: Path) -> Path:
    """The checkout `--clone` names, made at `target` unless one of `repo` is already there, so a
    run that stopped resumes. Signing in is the person's: a clone GitHub refuses names the command."""
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        url = origin_url(target) if (target / ".git").is_dir() else None
        # The same owner/name on another host is another repository.
        held = github_slug(url) if url else None
        if (held or "").lower() != repo.lower():
            raise Stop(f"{target} exists and is not a checkout of github.com/{repo}; name another directory, "
                       "or move it aside")
        # A run that could not set this up is run again.
        _sign_git_in()
    else:
        _sign_git_in()
        say("checkout", f"cloning {repo} to {target}")
        done = _git("clone", f"--filter={CLONE_FILTER}", "--no-checkout",
                    f"https://github.com/{repo}.git", str(target))
        if done.returncode:
            first = "" if shutil.which("gh") else "install GitHub's CLI (https://cli.github.com), "
            raise Stop(f"could not clone {repo}: {_said(done)}. Where that is a sign-in, only you can do it: "
                       f"{first}run `{GH_LOGIN}` as an account that reads {repo}, then run install again")
    if _git("-C", str(target), "rev-parse", "-q", "--verify", "HEAD").returncode:
        raise Stop(f"{target} holds no commit: a clone that did not finish, or {repo} has none yet; "
                   "move it aside, then run install again")
    # A clone made here, or one stopped before its files were written.
    if not _git("-C", str(target), "ls-files").stdout:
        branch = _git("-C", str(target), "symbolic-ref", "--short", "HEAD").stdout.strip()
        # Pointers for now: a machine whose git already names git-lfs may not have it until the
        # agent's tool kit is in, which hydrate_lfs comes after.
        done = _git("-C", str(target), "-c", "filter.lfs.smudge=", "-c", "filter.lfs.process=",
                    "-c", "filter.lfs.required=false", "checkout", branch)
        if done.returncode:
            lock = target / ".git" / "index.lock"
            left = f"; where no git is still running there, remove {lock}" if lock.exists() else ""
            raise Stop(f"could not check {repo} out at {target}: {_said(done)}{left}; run install again")
    say("checkout", str(target))
    return target


def hydrate_lfs(root: Path, cloned: bool) -> None:
    """Where the repository tracks files in LFS, set git-lfs up, its pre-push hook included, and fill
    in a checkout this install made: without it git writes pointer files and says nothing, and a push
    names objects it never uploads. The agent's tool kit links git-lfs
    into ~/.local/bin on a machine that has none, so this runs after the agent. It never stops the
    install."""
    tracked = _git("-C", str(root), "grep", "--cached", "-q", "-F", "filter=lfs", "--", ":(glob)**/.gitattributes")
    if tracked.returncode == 1:
        return
    if tracked.returncode:
        say("git-lfs", f"could not tell whether this repository uses LFS, so git-lfs was not set up: "
                       f"{_said(tracked)}; run install again once that is fixed")
        return
    kit = Path.home() / ".local" / "bin"
    on_path = shutil.which("git-lfs")
    tool = on_path or shutil.which("git-lfs", path=str(kit))
    if not tool:
        say("git-lfs", "this repository tracks files in LFS and git-lfs is not installed, so they are "
                       "pointer files and a push would not upload them; install it (https://git-lfs.com), "
                       "then run install again")
        return
    # Last, so nothing else the run would find changes.
    env = None if on_path else {"PATH": f"{os.environ.get('PATH', os.defpath)}{os.pathsep}{kit}"}
    failed = False

    def step(*args: str) -> None:
        nonlocal failed
        try:
            done = _git(*args, env=env)
            why = _said(done) if done.returncode else None
        except Stop as e:
            why = str(e)
        if why:
            failed = True
            say("git-lfs", f"`git {' '.join(a for a in args[args.index('lfs'):] if a[:1] != '-')}` failed: {why}; "
                           "run install again once that is fixed")

    if _git("config", "--global", "--get", "filter.lfs.process").returncode:
        step("lfs", "install", "--skip-repo")
    # The upload hook before the pull, so a pull that fails leaves a checkout that still uploads.
    why = _lfs_pre_push(root, env)
    if why:
        failed = True
        say("git-lfs", f"{why}, so a push may not upload LFS files; see that your pre-push hook runs "
                       "`git lfs pre-push \"$@\"` on the same standard input")
    if cloned:
        # git-lfs installs its hooks as it pulls, core.hooksPath's directory included, so it is given
        # one to throw away: the hook that uploads is already arranged.
        with tempfile.TemporaryDirectory() as nowhere:
            step("-C", str(root), "-c", f"core.hooksPath={nowhere}", "lfs", "pull")
    if not failed:
        say("git-lfs", "set up")
    if not on_path:
        say("git-lfs", f"it is in {kit}, which is not on this shell's PATH; add it, or your own git "
                       "cannot check LFS files out")


def _lfs_pre_push(root: Path, env: dict | None) -> str | None:
    """Have a push from this clone run git-lfs's upload, or say why that was not arranged. git-lfs
    writes its hook only into the clone's own directory, and only where nobody else's stands: the
    install never writes a person's hook, whose text cannot say what it runs, nor a directory
    core.hooksPath names, which is tracked or serves other repositories."""
    hook = Path(_git("-C", str(root), "rev-parse", "--path-format=absolute", "--git-path", "hooks/pre-push")
                .stdout.strip())
    common = _git("-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    if hook.parent != Path(common) / "hooks":
        return f"core.hooksPath names {hook.parent}, which the install does not write"
    # git ignores a hook that is not executable, whatever it says.
    if os.path.lexists(hook) and not os.access(hook, os.X_OK):
        return f"{hook} is not executable, so git does not run it"
    try:
        done = _git("-C", str(root), "lfs", "update", env=env)
    except Stop as e:
        return str(e)
    if not done.returncode:
        return None
    # It writes this hook before the others, so one of the person's own elsewhere leaves it written.
    try:
        text = hook.read_text(errors="replace")
    except OSError:  # absent, a directory, or unreadable
        return f"`git lfs update` did not write {hook}: {_said(done)}"
    if "command -v git-lfs" in text and 'git lfs pre-push "$@"' in text:
        return None
    return f"{hook} is a hook of your own, which the install does not write"


def tracks_source(root: Path, repo: str) -> str:
    """The repository's tracks document, if one is committed; otherwise where the skill drafts one."""
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "*tracks*.json"],
                            capture_output=True, text=True, timeout=10).stdout.split()
    for path in listed:
        try:
            doc = json.loads((root / path).read_text())
            if not tracksdoc.validate(doc, repo):
                return path
        except (OSError, ValueError):
            continue
    return DEFAULT_TRACKS


def refusal_proof(device_code: str) -> str:
    """The proof the console's refusal route checks against this grant's device code
    (console/src/lib/device-refusal.ts)."""
    digest = hashlib.sha256(b"2mw2lt device refusal v1\0" + device_code.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


# An invitation code as the console mints it (console/src/lib/invite.ts), typed in any case (#3930).
INVITE = re.compile(r"2MW(-[2-9A-HJKMNP-TV-Z]{4}){4}", re.IGNORECASE)
# A GitHub login, as the console reads the one install carries (#3954).
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}")


def ended(said: object, login: str | None) -> str:
    """The console's words for an ended sign-in. Its refusal for another account than the machine's
    cannot name the login (#3954), which this run carried, so it is named here."""
    said = str(said)
    return f"{said} This machine uses @{login}." if login and "than the one this machine uses" in said else said


def sign_in(console: str, scope: str, invite: str | None = None, login: str | None = None,
            named: bool = False) -> str:
    """A console session from a device grant, held in memory for this run only. `scope` is what
    the /device page shows the person this grant does."""
    # Which account the sign-in is held to, for an approval that never opens the page: an invitation
    # decides it in the browser alone, so a run carrying one says nothing here.
    held = "" if invite else f"&login={login}&named=1" if login and named else "&named=0"
    status, got = call("POST", f"{console}/api/auth/device/code?handoff=1{held}",
                       {"client_id": CLIENT, "scope": scope})
    if status != 200 or "device_code" not in got:
        raise Stop(f"the console would not start a sign-in ({status}): {got}")
    page = got.get("verification_uri_complete") or got["verification_uri"]
    code = re.sub(r"[^A-Za-z0-9]", "", got["user_code"]).upper()
    shown = f"{code[:4]}-{code[4:]}" if len(code) == 8 else got["user_code"]
    lifetime = float(got.get("expires_in") or 1800)
    interval, deadline = float(got.get("interval") or POLL), time.monotonic() + lifetime
    say("sign in", f"open {got['verification_uri']}")
    say("code", f"{shown} (expires in {elapsed(lifetime)})")
    if invite:
        # The approval page says which this invitation is, a team of their own or a seat in another's (doc 176).
        say("invite", "the approval page says whether it makes your own team or joins you to one")
    # An invitation decides the account; the machine's own login is only a guess at it (#4015).
    who = f"@{login}" if login and (named or not invite) else "the account your invitation is for" if invite else None
    carried = (f"&invite={invite.upper()}" if invite else "") + (f"&login={login}" if login else "") \
        + ("&named=1" if login and named else "")
    # A copied link must keep the same account constraint as the browser we open. Invitation
    # codes remain out of a local run's output; SSH's existing manual handoff below carries them.
    if not invite and page != got["verification_uri"]:
        say("link", f"{page}{'#' + carried[1:] if carried else ''}")
    say("", "only continue if you started this request in your terminal")
    if (why := unopened()) is None:
        # A person at a terminal gets time to copy the code. A tool driving install must never
        # wait for stdin; headless and SSH runs keep their existing handoff and polling.
        if sys.stdin.isatty():
            input("            Copy the code, then press Enter to open your browser… ")
        # Only the browser opened here holds the proof, so only it can end this grant when its sign-in
        # is refused (#3586). It is never printed: a printed proof is as public as the user code.
        # An invitation code rides the same fragment, for the sign-in door to carry to GitHub; like the
        # proof, a fragment reaches no server log. So does the login this machine signs in as (#3954),
        # which lets an invite waiting for that account admit it with no code. A login the person named
        # with --login is marked, so the approval page refuses another account outright (#4015).
        why = open_page(f"{page}#refusal={refusal_proof(got['device_code'])}{carried}")
    if why:
        # Opened by hand, the page still carries the invitation and the login, never the proof.
        say("", f"(nothing opened: {why}; open {page}{'#' + carried[1:] if carried else ''} in your own browser"
                + (f", signed in to GitHub as {who}" if who else "") + "; waiting…)")
        if got.get("phone_approval"):
            say("", "or ask your 2mw2lt session to run `verb.py join` with this code, and approve it on your phone")
    else:
        say("", f"(opened in your browser; sign in to GitHub as {who}; waiting…)" if who else "(opened in your browser; waiting…)")
    start = told = time.monotonic()
    while time.monotonic() < deadline:
        sleep(interval)
        if time.monotonic() >= deadline:
            break
        if time.monotonic() - told >= PROGRESS:
            told = time.monotonic()
            say("", f"waiting for the sign-in to be approved ({elapsed(told - start)}); if the page cannot use this code, "
                    "stop this and run it again for a fresh one")
        status, answer = waited("POST", f"{console}/api/auth/device/token", deadline,
                                {"grant_type": DEVICE_GRANT, "device_code": got["device_code"], "client_id": CLIENT})
        if status == 200 and answer.get("access_token"):
            say("", f"the sign-in is approved ({elapsed(time.monotonic() - start)})")
            return answer["access_token"]
        error = answer.get("error")
        if error == "slow_down":
            interval += 5
        elif error != "authorization_pending":
            reason = {"access_denied": "the request was denied; the terminal will stop",
                      "expired_token": "the code expired; run this again for a fresh code"}.get(error)
            raise Stop(f"sign-in ended: {ended(answer.get('error_description') or reason or error or status, login)}")
    raise Stop("the sign-in code expired; run this again")


PROGRESS = 60.0  # how often a wait that needs a person says it is still waiting
def elapsed(seconds: float) -> str:
    return f"{int(seconds) // 60}m{int(seconds) % 60:02d}s"


def valid_door(value: str) -> str:
    """`value` as door.py judges a configured door, or its InvalidDoor: the contract's grammar, and
    https off this machine, so no credential travels to a remote door in plaintext."""
    previous = os.environ.get("STEERING_DOOR")
    try:
        os.environ["STEERING_DOOR"] = value
        return door_mod.door()[0]
    finally:
        if previous is None:
            os.environ.pop("STEERING_DOOR", None)
        else:
            os.environ["STEERING_DOOR"] = previous


def checked_door(value: object, authority: str) -> str:
    """A console-returned or recorded workspace door, valid for the authority it names."""
    if not isinstance(value, str):
        raise Stop("the workspace answer carried no door")
    try:
        door = valid_door(value)
    except door_mod.InvalidDoor as e:
        raise Stop(str(e)) from None
    named = door_mod.split(door)[1]
    # A door by address names the workspace by its slugs, not the uuid the checkout is bound to:
    # the door's own authorities view, which names the uuid, is checked against the binding.
    if named != authority and (named is None or "/" not in named):
        raise Stop(f"the workspace door does not name {authority}")
    return door


def door_refused(door: str, check: str, why: str) -> Stop:
    """A refusal of `--door`, naming the check that made it (#11847)."""
    return Stop(f"--door {door} refused by its {check} check: {why}")


def same_platform(door: str | None, console: str) -> None:
    """Refuse a `--door` on another platform than this run signs in to."""
    if door is not None and door_mod.split(door)[0].lower() != console.lower():
        raise door_refused(door, "console", f"its platform is {door_mod.split(door)[0]}, and this run's "
                           f"console is {console} (STEERING_PLATFORM)")


def held_door(value: str) -> str:
    """The door `--door` names, judged before anything is asked of anyone: door.py's own rule, and a
    workspace's address, the one thing an install holds itself to."""
    try:
        door = valid_door(value)
    except door_mod.InvalidDoor as e:
        raise door_refused(value, "door", str(e).split(": ", 1)[-1]) from None
    if "/" not in (door_mod.split(door)[1] or ""):
        raise door_refused(door, "door", f"it names no workspace's address; {door_mod.GRAMMAR}")
    return door


def door_workspace(door: str, teams: list[dict], repo: str, bound: str | None) -> tuple[dict, dict]:
    """The team and workspace `door` names among the person's, by identity: its team's current slug or
    a former one, and its workspace's current slug or a former one, each of which coordination still
    routes. A current address is taken ahead of a former one. Checked before any admission write."""
    team_slug, slug = door_mod.split(door)[1].split("/", 1)
    named = []
    for t in teams:
        for w in t.get("workspaces") or []:
            address = w.get("address") if isinstance(w, dict) and isinstance(w.get("id"), str) else None
            if not isinstance(address, str) or "/" not in address:
                continue
            now_team, now_slug = address.split("/", 1)
            if (team_slug in (now_team, *(t.get("formerly") or []))
                    and slug in (now_slug, *(w.get("formerly") or []))):
                named.append((address == f"{team_slug}/{slug}", t, w))
    current = [(t, w) for now, t, w in named if now]
    found = current or [(t, w) for _, t, w in named]
    if len({w.get("workspace_id") for _, w in found}) > 1:
        raise door_refused(door, "workspace", "its address names several of your workspaces' former addresses: "
                           + ", ".join(f"{w.get('workspace_id')} (now {w['address']})" for _, w in found))
    if not found:
        raise door_refused(door, "workspace", f"no workspace of your teams has the address {team_slug}/{slug}, "
                           "now or formerly; sign in as a member of the team that door names")
    t, w = found[0]
    if (w.get("repo") or "").lower() != repo.lower():
        raise door_refused(door, "repository", f"it opens {w.get('workspace_id')}, whose repo is "
                           f"{w.get('repo') or 'none'}, and this install's repository is {repo or 'none: it is a folder of them'}")
    if is_uuid(bound) and bound != w.get("workspace_id"):
        raise door_refused(door, "binding", f"it opens {w.get('workspace_id')}, and this checkout is bound to "
                           f"{bound}; run `install.py uninstall` here first to install it elsewhere")
    return t, w


def held_view(asked: str, door: str, view: dict) -> dict | None:
    """The view of the checkout's recorded `door` kept when `asked`, the door `--door` names, opens the
    same workspace: its own address, or a door this machine's credential opens as that workspace. None
    when this machine cannot tell, which the sign-in then resolves by identity (door_workspace)."""
    if door_mod.authority(asked) == door_mod.authority(door):
        return view
    other = authorities(asked)
    if other is not None and opened(other) is not None:
        if opened(other) != opened(view):
            raise door_refused(asked, "binding", f"it opens {opened(other)}, and this checkout is bound to "
                               f"{opened(view)} at {door}; run `install.py uninstall` here first to install it elsewhere")
        return view
    say("machine", f"{door} is this checkout's door, and this machine cannot tell which workspace {asked} opens; "
                   "signing in to resolve it")
    return None


def assigned(line: str) -> tuple[str, str]:
    """The key a `.env` line assigns and its value, as every reader of a checkout's `.env` reads it
    (door.configured_door): a line `record` replaces is one these readers would have read."""
    key, _, value = line.strip().partition("=")
    return key, value.strip().strip('"').strip("'")


def env_door(root: Path) -> str | None:
    """The door the checkout's `.env` names, unjudged."""
    for line in (root / ".env").read_text().splitlines():
        key, value = assigned(line)
        if key == "STEERING_DOOR" and value:
            return value
    return None


def recorded_door(root: Path, authority: str) -> str | None:
    try:
        named = env_door(root)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise Stop(f"could not read {root / '.env'}: {e.strerror or e}") from None
    return checked_door(named, authority) if named else None


def recorded_alias(root: Path) -> str | None:
    """The alias door the checkout's `.env` names, if it names one: the route the cut removed, which
    install replaces with the workspace's address rather than keeps (go-alias-removal-design.md)."""
    try:
        named = env_door(root)
    except OSError:
        return None
    return door_mod.alias_door(named) if named else None


def read_record(path: Path) -> str | None:
    """`path`'s text, or None when it is absent. Any other failure to read it is a Stop: a record
    that cannot be read says nothing about what it holds, so nothing may be let go of on a reading
    of it as nothing."""
    try:
        return path.read_text()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        raise Stop(f"{path} cannot be read ({getattr(e, 'strerror', None) or e}); fix it or remove it by hand, "
                   "then run this again") from None


def present(path: Path) -> bool:
    """Whether `path` may hold something: only its absence says it holds nothing. One whose presence
    cannot be told is held, kept and named, never let go of as absent."""
    try:
        os.stat(path)
    except FileNotFoundError:
        return False
    except OSError:
        pass
    return True


def registered() -> list[tuple[str, machine_workspaces.Entry]]:
    """This machine's registry entries, by key. One that cannot be read or does not parse is a Stop,
    as a registry that cannot be listed is: which checkout and door it holds is unknown, and a door
    another checkout holds is never let go of on a guess. A registry never written holds none."""
    where = machine_workspaces.directory(Path.home())
    try:
        files = sorted(f for f in where.iterdir() if f.suffix == ".json")
    except FileNotFoundError:
        return []
    except OSError as e:
        raise Stop(f"this machine's registry, {where}, cannot be listed ({e.strerror or e}); fix that, "
                   "then run this again") from None
    found = []
    for f in files:
        text = read_record(f)
        if text is None:
            continue  # removed since it was listed
        try:
            found.append((f.stem, machine_workspaces.parse(text)))
        except ValueError as e:
            raise Stop(f"{f} is not a registry entry ({e}); fix it or remove it by hand, then run this again") from None
    return found


def registrations(root: Path, door: str | None = None) -> list[str]:
    """The keys of this machine's registry entries serving the checkout at `root`, at `door` if named."""
    return [key for key, e in registered()
            if machine_workspaces.same(e.root, root) and (door is None or e.door == door.rstrip("/"))]


def held_elsewhere(root: Path, door: str) -> Path | None:
    """Another checkout this machine registers at `door`: the credential keyed by that door is its,
    whatever this checkout's own files say, so this checkout neither revokes nor removes it."""
    return next((e.root for _, e in registered()
                 if e.door == door.rstrip("/") and not machine_workspaces.same(e.root, root)), None)


# Its DNS record and tunnel were deleted on 2026-10-10, so no door on it answers again (the machine's
# activate.deadHost).
RETIRED_HOST = "door.2mw2lt.com"


def retired(door: str) -> bool:
    """Whether `door` is one nothing answers any more: an alias door, whose route the cut removed, or
    one on the retired host. Nothing is asked of it; a checkout at it is admitted again."""
    return door_mod.alias_door(door) is not None or (urllib.parse.urlsplit(door).hostname or "").lower() == RETIRED_HOST


def owned_doors(root: Path) -> list[str]:
    """The doors this machine's own records hold for the checkout at `root`: its registry entries, and
    both sides of an unfinished admission, the doors it held before and the one it was admitted at. A checkout's own `.env` is no such record: it
    may be stale, or another checkout's copy, so a door it alone names is never let go of here."""
    move = moving(root)
    return list(dict.fromkeys([*(e.door for _, e in registered() if machine_workspaces.same(e.root, root)),
                               *(move["priors"] if move else []), *([move["door"]] if move and move["door"] else [])]))


def _move_path(root: Path) -> Path:
    named = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]
    return machine_workspaces.directory(Path.home()).parent / "moves" / f"{named}.json"


def moving(root: Path) -> dict | None:
    """The admission of `root` a run recorded before writing its `.env` and has not finished: the door
    coordination admitted it at, and the doors this machine held for it before. A run stopped between
    `.env` and the binding resumes on it, and lets go of those doors then."""
    journal = _move_path(root)
    text = read_record(journal)
    if text is None:
        return None
    try:
        d = json.loads(text)
    except ValueError:
        d = None
    if (not isinstance(d, dict) or d.get("root") != str(root.resolve()) or not isinstance(d.get("door"), str)
            or not isinstance(d.get("priors"), list) or not all(isinstance(p, str) for p in d["priors"])):
        # It may name doors whose credentials this machine still holds: read as none, they would be lost.
        raise Stop(f"{journal} is not a record of {root}'s admission; end this machine's admission at any door it "
                   "names from the desk, then remove it by hand and run this again")
    return d


def finish_move(root: Path, held: list[str] = ()) -> None:
    """The journal of `root`'s admission, ended: the new binding and registry entry are durable, so no
    resumed run has a door left to let go of but `held`, the doors whose credential was kept, which it
    goes on naming as this checkout's so the next run, or an uninstall, asks again."""
    if held:
        begin_move(root, "", list(held))
    else:
        _move_path(root).unlink(missing_ok=True)


def journaled_destination(move: dict | None, door: str | None, repo: str) -> tuple[str, dict] | None:
    """The door an unfinished admission of this checkout recorded, and its authorities view, when this
    machine's credential still opens it, as coordination's, for the workspace serving `repo`: a run
    stopped before `.env` or the binding named it resumes there, signing nobody in. None when there is
    no such journal, it names the door the checkout holds already, or its door does not answer so."""
    named = (move or {}).get("door") or ""
    if not named or named == (door or "").rstrip("/") or retired(named):
        return None
    try:
        view = authorities(named)
    except Stop:
        return None
    if (view is None or view.get("coordination") is not True or opened(view) is None
            or (serves(view) or "").lower() != repo.lower()):
        return None
    return named, view


def hold_doors(root: Path, doors: list[str]) -> None:
    """`doors` named by `root`'s move journal as this checkout's, beside what it names already: written
    before anything of them goes, so a run stopped part-way, or a door whose credential is kept, leaves
    them to the next run, which owns them by this record (`owned_doors`)."""
    move = moving(root) or {"root": str(root.resolve()), "door": "", "priors": []}
    named = list(dict.fromkeys([*move["priors"], *doors]))
    if named != move["priors"]:
        p = _move_path(root)
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        spool.write_atomic(p, json.dumps({**move, "priors": named}), mode=0o600)


def begin_move(root: Path, door: str, priors: list[str]) -> None:
    p = _move_path(root)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    spool.write_atomic(p, json.dumps({"root": str(root.resolve()), "door": door.rstrip("/"), "priors": priors}), mode=0o600)


def is_uuid(value: object) -> bool:
    """Whether `value` is a workspace's id as coordination writes one."""
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value.lower()
    except ValueError:
        return False


def go_access(console: str, token: str) -> dict:
    """What coordination says the terminal's person may select."""
    status, got = call("GET", f"{console}/api/v1/access", token=token)
    if status == 404:
        raise Stop(f"{console} serves no coordination routes, and install speaks only coordination; "
                   "check STEERING_PLATFORM names the platform, or ask its operator")
    if status != 200 or not isinstance(got.get("teams"), list):
        raise Stop(f"coordination refused this terminal's access ({status}): {got.get('code') or got}; "
                   "run install again to sign in afresh")
    return got


def checked_login(access: dict, carried: str | None, named: bool) -> str | None:
    """The GitHub login the console's access answer names the sign-in as, said in the terminal so a
    wrong browser profile is announced rather than silently landing the repository in that account's
    team (#6216). Where the login this run carried was the one to sign in as — not an invitation's
    account — a mismatch is refused here, before any team or workspace step, because the approval
    page's own guard never saw a page opened without its fragment. None when the answer names no
    login, which a release before this one does."""
    login = access.get("github_login")
    if not isinstance(login, str) or not LOGIN.fullmatch(login):
        return None
    say("signed in", f"@{login}")
    if named and isinstance(carried, str) and LOGIN.fullmatch(carried) and login.lower() != carried.lower():
        raise Stop(f"you signed in to the console as @{login}, and this machine's GitHub account is "
                   f"@{carried}; run install again and approve it as that account, or name the "
                   "account to install with --login")
    return login


def let_go(priors: list[str], authority: str, door: str, root: Path) -> tuple[bool, list[str]]:
    """The doors this checkout was bound to before, once coordination's admitted it at `door`: each
    one's credential, and this checkout's registration at it, go from this machine, and each that
    went is said. A registration is let go of only where it names this checkout at that door, never
    by the binding alone, which may be stale. Whether any moved, and the doors whose credential is
    kept, which the move's journal goes on naming (`finish_move`) so the next run asks again."""
    left, held = False, []
    # Every door to let go of is named first, so one stopped at a later door's lock, or kept, is still
    # this checkout's to the next run whatever an earlier run's journal named.
    hold_doors(root, [d for d in priors if d.rstrip("/") != door.rstrip("/")])
    for left_door in priors:
        if left_door.rstrip("/") == door.rstrip("/"):
            continue
        left, gone, placed = True, [], None
        if (other := held_elsewhere(root, left_door)) is not None:
            say("machine", f"{left_door}: its credential kept, {other} being registered at it")
        else:
            ended = end_at(left_door)
            if ended is None:
                # Its registrations stay with it, and so does the move's journal: the next run lets go again.
                raise Stop(f"{left_door}: its credential's lock could not be taken, so nothing of it was let go; "
                           "run the install again")
            placed = ended[3]
            if ended[2]:
                held.append(left_door)
            elif ended[1]:
                gone.append("credential")
        for _ in machine_workspaces.remove(machine_workspaces.directory(Path.home()),
                                           lambda: [k for k in registrations(root, left_door) if k != authority]):
            gone.append("registration")
            machine_workspaces.poke()
        if held and held[-1] == left_door:
            say("machine", f"{left_door}: its credential kept, which the next run lets go of again"
                           + (f"; {' and '.join(gone)} removed from this machine" if gone else ""))
        elif placed:
            say("machine", f"{left_door}: its enrolment kept for the placement {placed}"
                           + (f"; {' and '.join(gone)} removed from this machine" if gone else ""))
        else:
            say("machine", f"{left_door}: {' and '.join(gone)} removed from this machine" if gone
                else f"{left_door}: nothing of it was left on this machine")
    # The journal stays: a run that stops before the new binding and registry entry are durable resumes
    # on it and lets go of these doors again; `finish_move` ends it once they are.
    return left, held


def admit_on_go(console: str, token: str, access: dict, repo: str, team: str | None,
                door: str | None = None, bound: str | None = None) -> tuple[str, str, str, bool]:
    """This machine admitted to the workspace serving `repo`, on the person's terminal session, by
    what coordination says the repository is (go-dc2-onboarding-design.md §5): a team of theirs
    serves it; they own a team, which installs it; or they hold an operator's team of their own,
    which they create with it. Its door, workspace uuid, team id, and whether the person owns that team.

    The door is the workspace's address, whatever door the checkout recorded before
    (go-alias-removal-design.md D2): the alias door a checkout held is replaced, not kept.

    With `door`, the workspace that door names is the only one admitted to, nothing is created, and a
    checkout bound to another workspace is refused, all before the approval (#11847)."""
    teams, intents = selectable(access, team)
    serving = [(t, w) for t in teams for w in t.get("workspaces") or []
               # GitHub reads a repository's name in any case, as coordination compares it.
               if isinstance(w, dict) and isinstance(w.get("repo"), str) and w["repo"].lower() == repo.lower()
               and isinstance(w.get("id"), str)]
    if door is None and len(serving) > 1:
        raise Stop(f"several of your teams serve {repo}; name one with --team: "
                   + ", ".join(f"{t['name']} ({t['id']})" for t, _ in serving))
    created = False
    if door is not None:
        t, w = door_workspace(door, teams, repo, bound)
        say("team", f"{t['name']}{'' if t.get('owner') else ' (you joined it)'}")
        say("workspace", f"{w['id']} found at {door}")
    elif serving:
        t, w = serving[0]
        say("team", f"{t['name']}{'' if t.get('owner') else ' (you joined it; installing a new repository is its owner’s)'}")
        say("workspace", f"{w['id']} found")
    elif folder := next((w for t in teams for w in t.get("workspaces") or [] if isinstance(w, dict) and not w.get("repo")
                         and any((r.get("repository") or "").lower() == repo.lower() for r in w.get("repositories") or [])), None):
        raise Stop(f"{repo} is one of the repositories of {folder.get('name') or folder.get('address')}, a workspace of a "
                   "folder: run install on the folder that holds this checkout, not on the checkout")
    else:
        t, intent = installing_team(access, teams, intents, repo)
        if t is not None:
            w = create_workspace(console, token, t["id"], repo)
        else:
            t, w = create_team(console, token, intent, repo)
            created = True
    door, workspace_id = admitted(console, token, w)
    tell_browser(console, token, {"repo": repo, "team": t["id"], "created": created})
    return door, workspace_id, t["id"], t.get("owner") is True


def selectable(access: dict, team: str | None) -> tuple[list[dict], list[dict]]:
    """The person's teams, and the teams of their own an operator gave them, `team`'s alone where it is named: by its
    id, else by the address it has now, else by a former one, as the approval page reads it (install-team-choice.ts)."""
    # A team without an id is passed over, as a malformed workspace is; one without a name is named by its id.
    teams = [{**t, "name": t.get("name") or t["id"]} for t in access["teams"]
             if isinstance(t, dict) and isinstance(t.get("id"), str)]
    # An operator's team of one's own does not exist yet; --team names it by the id it will take.
    intents = [i for i in access.get("invitations") or [] if isinstance(i, dict) and i.get("kind") == "team"
               and (team is None or i.get("team_id") == team)]
    if team is not None:
        by_id = [t for t in teams if t["id"] == team]
        teams = by_id if by_id or intents else ([t for t in teams if t.get("slug") == team]
                                                or [t for t in teams if team in (t.get("formerly") or [])])
    if team is not None and not teams and not intents:
        raise Stop(f"you are not a member of team {team}; name one of yours with --team, by its address or id, or leave it out")
    return teams, intents


def installing_team(access: dict, teams: list[dict], intents: list[dict], what: str) -> tuple[dict | None, dict | None]:
    """The team `what` is installed in, which none of the person's serves: the one they own, or, where no team of
    theirs can take it, the operator's authorization of one of their own. Never both."""
    owned = [t for t in teams if t.get("owner")]
    if owned and intents:
        raise Stop(f"none of your teams serves {what}, and you could install it in a team you own or in the "
                   "team of your own an operator gave you; name one with --team: "
                   + ", ".join([f"{t['name']} ({t['id']})" for t in owned]
                               + [f"a new team of your own ({i.get('team_id')})" for i in intents]))
    if owned or teams and not intents:
        if not owned:
            raise Stop(f"none of your teams serves {what}, and only a team's owner installs a new repository; "
                       f"ask the owner of {', '.join(t['name'] for t in teams)} to install it")
        if len(owned) > 1:
            raise Stop(f"none of your teams serves {what}, and you own several; name the one to install it in "
                       "with --team: " + ", ".join(f"{t['name']} ({t['id']})" for t in owned))
        say("team", f"{owned[0]['name']} (yours)")
        return owned[0], None
    # No team of theirs can take it; an operator's team of their own can, whatever they joined.
    if not intents:
        if access.get("invitations"):
            raise Stop("you are in no team yet; redeem your invitation from the desk, then run install again")
        raise Stop("you are in no team yet, and no team of your own was given to your GitHub account; "
                   "ask the platform's operator for one, or a team's owner for an invitation")
    return None, intents[0]


def admitted(console: str, token: str, w: dict) -> tuple[str, str]:
    """This machine admitted to the workspace `w`, as access or a creation names it, on the person's terminal
    session: the workspace's door and its uuid."""
    workspace_id, address = w.get("workspace_id"), w.get("address")
    if not is_uuid(workspace_id):
        raise Stop(f"coordination named {w['id']} with no workspace_id ({workspace_id!r}), which this "
                   "plugin binds a checkout to; it runs a release before the alias window, so ask its operator")
    if not isinstance(address, str) or door_mod.split(f"{console}/{address}")[1] != address:
        raise Stop(f"coordination named {w['id']} with no address ({address!r}) to reach it at; ask its operator")
    door = f"{console}/{address}"
    # Before an approval is asked for: one no enrolment could take would be minted for nothing.
    if (tag := credential.enrolment_tag(credential.path_for(door))) is not None:
        raise Stop(f"{door} holds the enrolment {tag}, a placement of this machine, which an install never writes "
                   "over: take the machine back from that workspace first, then install again")
    try:
        approval = credential.approve(console, door, token, key=str(uuid.uuid4()))
        # The credential names the alias while the window is open, so a rollback renews (D8).
        credential.enrol_native(door, console, w["id"], approval["secret"])
    except credential.RefusedHere as e:
        raise Stop(f"this machine's own credential files refused its admission, and coordination was not asked: {e}") from None
    except credential.NoCredential as e:
        raise Stop(f"coordination would not admit this machine: {e}") from None
    return door, workspace_id


def tell_browser(console: str, token: str, outcome: dict) -> None:
    """The browser follows this sign-in's actual admission outcome. A new machine in an existing
    one-workspace team must not be asked to name it again. Older consoles have no such route."""
    status, outcome = waited("POST", f"{console}/api/install/admitted", time.monotonic() + 60, outcome, token)
    if status not in (200, 404):
        raise Stop(f"the console could not carry on this install in your browser ({status}): "
                   f"{outcome.get('error') or status}; run install again to resume")
    if status == 200 and outcome.get("recorded") is not True:
        raise Stop("the console did not record this install's outcome, so your browser cannot carry on; "
                   "run install again to resume")


def go_created(console: str, path: str, body: dict, token: str, what: str, said: dict[str, str] | None = None) -> dict:
    """A creation on the person's terminal session under one key, so a lost answer's retry is the
    same creation; a capacity deferral is waited through, as progress. `said` gives this caller's own
    sentence for a refusal, by its check."""
    key, start = str(uuid.uuid4()), time.monotonic()
    deadline = start + GRANT
    while True:
        status, got = waited("POST", f"{console}{path}", deadline, body, token, key)
        if status == 200:
            return got
        code = got.get("code") or got.get("error") or status
        if status == 503 and str(code).endswith("-cap-reached") and time.monotonic() < deadline:
            say("", f"the platform is at its {code.removesuffix('-reached')}; waiting to {what} ({elapsed(time.monotonic() - start)})")
            sleep(POLL * 6)
            continue
        if own := (said or {}).get(str(code)):
            raise Stop(own)
        # Its sentence says what to do next; the code and the detail are what an operator looks up.
        told = "".join(f". {str(got[part]).rstrip('.')}" for part in ("title", "detail") if got.get(part))
        raise Stop(f"coordination would not {what} ({status}): {code}{told}")


def create_workspace(console: str, token: str, team: str, repo: str) -> dict:
    """`repo` installed in the owner's team (§5, case 2): its new workspace."""
    # No alias: coordination mints the workspace's, and answers its address, the door's.
    got = go_created(console, f"/api/v1/teams/{team}/workspaces", {"repository": repo}, token, f"install {repo}")
    if not isinstance(got.get("id"), str):
        raise Stop(f"coordination installed {repo} and named no workspace id: {got}")
    say("workspace", f"{got['id']} created" + (", reading the team's GitHub installation" if got.get("source") else ""))
    return got


def create_team(console: str, token: str, intent: dict, repo: str) -> tuple[dict, dict]:
    """The team an operator gave this person, created with `repo` as its first workspace (§5,
    case 5): the team, and the workspace."""
    owner = repo.split("/")[0]
    got = go_created(console, "/api/v1/teams", {"authorization": intent.get("id"), "team_name": owner,
                                                "workspace_name": repo}, token, "create your team")
    made = got.get("workspace")
    if not isinstance(got.get("id"), str) or not isinstance(made, dict) or not isinstance(made.get("id"), str):
        raise Stop(f"coordination created your team and named no team or workspace id: {got}")
    say("team", f"{owner} created (yours)")
    say("workspace", f"{got['workspace']['id']} created")
    return {"id": got["id"], "name": owner, "owner": True}, got["workspace"]


# What the person does about a Connect GitHub claim coordination refused, by the refusal's check.
SIGN_IN_AGAIN = "your console sign-in ended or could not be verified again: sign in on {console}/ again, then choose Connect GitHub again"
CLAIM_REFUSED = {
    "installation-not-visible": "GitHub shows your account no 2mw2lt App installation on {owner}: install the App "
                                "there with {repo} among its repositories, then choose Connect GitHub again",
    "repository-not-in-installation": "the App is installed on {owner} without {repo}: add {repo} to the "
                                      "installation's repositories on GitHub, then choose Connect GitHub again",
    "not-admin": "your GitHub account is not an admin of {owner}: an admin of {owner} connects it, or makes you one",
    "github-user-mismatch": "GitHub answered for another account than the one you signed in to 2mw2lt with: "
                            "sign in to GitHub as that account, then choose Connect GitHub again",
    "github-unlinked": "your console account is not linked to GitHub: sign in on {console}/ with GitHub, "
                       "then choose Connect GitHub again",
    "exchange-failed": "GitHub's sign-in code was spent or had expired: choose Connect GitHub again",
    "owner-required": "it was asked by a member, and only the team's owner connects GitHub",
    # The webhook's own claim when Connect GitHub's return never arrived (#7912).
    "membership-unreadable": "GitHub would not say whether you administer {owner}: choose Connect GitHub again, and if "
                             "it repeats tell the operator",
    "installation-revoked": "the App was uninstalled from {owner}, or released, after you installed it: install it "
                            "again, then choose Connect GitHub again",
    "installation-held-elsewhere": "another team already holds the App's installation on {owner}: its owner releases it "
                                   "in its console first",
    "owner-replaced": "the team's owner changed since you installed the App: its owner now chooses Connect GitHub",
    "owner-unverified": "your console account no longer verifies as the GitHub account that installed the App: sign "
                        "in on {console}/ with that account, then choose Connect GitHub again",
    "reconcile-timeout": "GitHub did not answer in time to finish the connection: choose Connect GitHub again",
    "member-removed": "the account that asked is no longer a member of the team: the team's owner connects GitHub",
    "principal-membership-removed": "the account that asked is no longer a member of the team: the team's owner connects GitHub",
    **{check: SIGN_IN_AGAIN for check in ("not-authenticated", "principal-expired", "identity-stale", "binding-expired",
                                          "binding-revoked", "session-refused", "session-credential-superseded",
                                          "session-epoch-stale")},
}


# An installation an organization's owner approved for a person who asked holds what that person can write to.
REQUESTER_WITHHELD = {
    "requester-access-unproven": "the 2mw2lt App on {owner} was approved for a person who cannot write to {repo}: an admin "
                                 "of {owner} gives them write access on GitHub",
    "requester-access-lost": "the 2mw2lt App on {owner} was approved for a person who can no longer write to {repo}: an "
                             "admin of {owner} gives them write access again on GitHub",
    "requester-access-unread": "GitHub has not said whether the person the 2mw2lt App on {owner} was approved for can still "
                               "write to {repo}; it is asked again",
    "requester-account-gone": "GitHub has no account any more for the person the 2mw2lt App on {owner} was approved for: an "
                              "admin of {owner} connects the App themselves",
}
CLAIM_REFUSED |= REQUESTER_WITHHELD


def claim_refused(refused: dict, repo: str, console: str) -> str:
    """A refused Connect GitHub claim, in the words the person waiting on it acts on."""
    check, request = refused.get("check") or "unknown", refused.get("request") or "none"
    remedy = CLAIM_REFUSED.get(check)
    if remedy:
        return f"Connect GitHub was refused ({check}): " + remedy.format(owner=repo.split("/")[0], repo=repo, console=console)
    return (f"Connect GitHub was refused ({check}), a refusal this install does not recognise: choose Connect GitHub "
            f"again, and if it repeats tell the operator, quoting reference {request}")


def withheld(got: dict, repo: str) -> str | None:
    """Why the team's own installation holds nothing for `repo` when GitHub, not a missing Connect
    GitHub, is why: the one act that mends it, or that none is needed (#13051)."""
    w = got.get("waiting")
    check = w.get("check") if isinstance(w, dict) else None
    owner = repo.split("/")[0]
    if check == "installation-suspended":
        return f"GitHub has suspended the 2mw2lt App on {owner}: an admin there unsuspends it in the App's settings on GitHub"
    if check == "installation-confirming":
        return f"the 2mw2lt App was unsuspended on GitHub; 2mw2lt is confirming it reaches {repo} again, which takes a few minutes"
    if check == "installation-unconfirmed":
        return (f"the 2mw2lt App was unsuspended on {owner}, but for an hour since it could not reach {repo}: an admin there "
                "suspends and unsuspends it again in the App's settings on GitHub")
    if check == "repository-removed":
        return f"{repo} was taken out of the 2mw2lt App on GitHub: an admin of {owner} adds it back in the App's settings on GitHub"
    if check in REQUESTER_WITHHELD:
        return REQUESTER_WITHHELD[check].format(owner=owner, repo=repo)
    return None


def reconciling(got: dict, repo: str, console: str) -> str | None:
    """Where GitHub's notice of the installation stands while it keeps the repository unreadable: a
    failure retried each minute, or the check it settled on without the repository's source."""
    r = got.get("reconciling")
    if not isinstance(r, dict):
        return None
    check = r.get("check") or "unknown"
    if r.get("settled"):
        if check in CLAIM_REFUSED:
            return claim_refused({"check": check, "request": r.get("at")}, repo, console)
        return f"the App is connected, but {repo} was not set up to be read ({check}): choose Connect GitHub again on {console}/"
    return f"GitHub's notice of the installation is being retried each minute ({check})"


def wait_for_go_grant(console: str, door: str, token: str, team: str, repo: str, owner: bool) -> None:
    """The grant waited for on the person's terminal session, as a first admission does."""
    url = f"{console}/api/v1/teams/{team}/installations?{urllib.parse.urlencode({'repository': repo})}"

    def read(deadline: float) -> dict:
        status, got = waited("GET", url, deadline, token=token)
        if status != 200:
            raise Stop(f"coordination could not say whether the App reaches {repo} ({status}): "
                       f"{got.get('code') or got}; run install again, or ask the operator if it repeats")
        return got
    wait_for_installation(read, console, door, repo, owner)


def wait_for_door_grant(door: str, console: str, repo: str) -> None:
    """The grant waited for on the machine's credential, as the door's authorities view answers it,
    so a run that resumes on an admitted checkout signs nobody in (#7928)."""
    def read(deadline: float) -> dict:
        status, got = waited("GET", f"{door}/steering/authorities", deadline)
        installation = got.get("installation")
        if status != 200 or not isinstance(installation, dict):
            raise Stop(f"the workspace's door could not say whether the App reaches {repo} ({status}): "
                       f"{got.get('code') or got.get('error') or got}; run install again, or ask the operator if it repeats")
        return installation
    wait_for_installation(read, console, door, repo, None)


def connect_step(repo: str, desk: str) -> str:
    """What the team's owner does to give the App `repo`. The account menu offers Connect GitHub only
    while the workspace reads no repository, so where it offers none the team holds the installation
    already, and GitHub's own settings for it are where `repo` is given back. `desk` is the
    workspace's own pinned desk, never the console's root (#11915)."""
    return (f"choose Connect GitHub in the account menu on {desk}, or, where the menu offers none, add {repo} "
            f"to the App's installation in {repo.split('/')[0]}'s GitHub settings")


def wait_for_installation(read, console: str, door: str, repo: str, owner: bool | None) -> None:
    """Until the team holds the App's installation on `repo`, which is when its workspace's source
    is read: the owner connects GitHub from the desk; anyone else asks them to. A claim coordination
    refuses is said once, with what to do about it, and the wait goes on: a retry may hold. `owner`
    is None where the run cannot tell whether the person is the team's owner. Nothing is opened: a
    browser that approved the sign-in has already carried on to GitHub (#11915), so the pinned desk
    is printed for one that did not, or for a run that signed nobody in."""
    deadline = time.monotonic() + GRANT
    seen: set = set()
    last: list = []
    # What GitHub did to the team's own installation, while it holds: Connect GitHub mends none of it,
    # so it stands in place of that advice (#13051).
    reason: list = []

    def held() -> bool:
        got = read(deadline)
        refused = got.get("refused")
        if isinstance(refused, dict) and (refused.get("request"), refused.get("at")) not in seen:
            seen.add((refused.get("request"), refused.get("at")))
            last[:] = [refused]
            say("github", claim_refused(refused, repo, console) + " (still waiting…)")
        why = withheld(got, repo)
        reason[:] = [why] if why is not None else []
        if why is not None and why not in seen:
            seen.add(why)
            say("github", why + " (still waiting…)")
        # A held installation whose notice is still retrying, or settled unsourced, is not readable yet.
        if (pending := reconciling(got, repo, console)) is not None:
            if pending not in seen:
                seen.add(pending)
                say("github", pending + " (still waiting…)")
            return False
        return got.get("held") is True

    if held():
        say("github", f"the 2mw2lt App reaches {repo}")
        return
    say("github", f"the 2mw2lt App cannot read {repo} yet")
    if reason:
        pass
    elif owner:
        say("", f"install the App on GitHub's page, which your browser opened after you approved; or "
                f"{connect_step(repo, door)} (waiting…)")
    elif owner is None:
        say("", f"the team's owner, signed in with GitHub, connects it: {connect_step(repo, door)}; "
                "anyone else asks them to (waiting…)")
    else:
        say("", "only the team's owner, signed in with GitHub, connects it: ask them to (waiting…)")
    start = told = time.monotonic()
    while not held():
        if time.monotonic() - told >= PROGRESS:
            told = time.monotonic()
            say("", f"waiting for the App to reach {repo} ({elapsed(told - start)})")
        if time.monotonic() >= deadline:
            if reason:
                raise Stop(f"the App does not reach {repo} yet: {reason[0]}; then run this again")
            if last:
                raise Stop(f"the App does not reach {repo} yet. {claim_refused(last[0], repo, console)}; then run this again")
            raise Stop(f"the App does not reach {repo} yet. The team's owner, signed in with GitHub, connects it: "
                       f"{connect_step(repo, door)}; then run this again")
        sleep(POLL)
    say("", f"{repo} is readable after ({elapsed(time.monotonic() - start)})")


NEVER_ADMITTED = "this machine has no credential for it"


def authorities(door: str) -> dict | None:
    """The door's authorities view on this machine's credential, or None when this machine is not
    admitted to the workspace: it holds no credential for the door, or the door refuses it."""
    view, why = authorities_or_why(door)
    if view is None and why != NEVER_ADMITTED:
        say("machine", f"{why}; admitting this machine again")
    return view


def authorities_or_why(door: str) -> tuple[dict | None, str]:
    """The door's authorities view on this machine's credential, or None and why there is none to read."""
    try:
        if not credential.for_url(f"{door}/steering/authorities"):
            return None, NEVER_ADMITTED
    except credential.NoCredential as e:
        return None, f"this machine's credential is not usable ({e})"
    status, got = call("GET", f"{door}/steering/authorities")
    if status in (401, 403):
        return None, f"the workspace's door refused this machine ({status})"
    if status == 404:
        return None, "the workspace's door has no authorities view"
    if status != 200:
        raise Stop(f"the workspace's door answered {status} for its authorities: {got.get('error') or got}; "
                   "run install again, or ask the operator if it repeats")
    return got, ""


READY_POLL = 5.0
READY_WAIT = 120.0  # how long the end of the install waits, in all, for what this machine can start
READY_ASK = 20.0  # how long one request of that wait may take
WORKER = "a worker (a coding agent 2mw2lt runs for you)"
SETTLED = 30.0  # how long an answer that something is in the way stands before it is said


def within(seconds: float, fn):
    """`fn`'s answer, or `Unanswered` once `seconds` have passed. A socket's timeout bounds neither a name's lookup
    nor an answer that trickles in, so `fn` runs on a thread this leaves behind; a credential it was renewing is
    recovered under its pending key by the next renewal."""
    done: queue.SimpleQueue = queue.SimpleQueue()
    context = contextvars.copy_context()

    def run() -> None:
        try:
            done.put((context.run(fn), None))
        except BaseException as e:  # raised again below, on the thread that asked
            done.put((None, e))
    threading.Thread(target=run, daemon=True).start()
    try:
        got, failed = done.get(timeout=max(seconds, 0.0))
    except queue.Empty:
        raise Unanswered("timeout") from None
    if failed is not None:
        raise failed
    return got


def is_reading(answer: dict) -> bool:
    """Whether the door's answer is a reading this install can say (protocol.MachineReadiness)."""
    def blocks(got: object) -> bool:
        return isinstance(got, list) and all(
            isinstance(b, dict) and isinstance(b.get("said"), str) and b["said"]
            and isinstance(b.get("fix", ""), str) and isinstance(b.get("lifts", ""), str) for b in got)
    worker = answer.get("worker")
    return (isinstance(answer.get("host"), str) and blocks(answer.get("reviews_off")) and isinstance(worker, dict)
            and worker.get("state") in ("ready", "blocked", "unknown") and blocks(worker.get("blocks"))
            and (worker["state"] == "blocked") == bool(worker["blocks"]) and isinstance(worker.get("why", ""), str)
            and waits(worker))


def waits(worker: dict) -> bool:
    """Whether what the reading says a worker would wait for, if it says any, is in the shape this install can say."""
    wait = worker.get("waits")
    return wait is None or (worker["state"] == "unknown" and isinstance(wait, dict) and isinstance(wait.get("said"), str)
                            and bool(wait["said"]) and isinstance(wait.get("until") or "", str))


def until(stamp: str | None) -> str:
    """When a wait ends, on this machine's clock, with its date where that is not today's; "" where none is known."""
    try:
        at = datetime.datetime.fromisoformat(stamp or "").astimezone()
    except ValueError:
        return ""
    today = datetime.datetime.fromtimestamp(time.time()).date() == at.date()
    return f", until {at:%H:%M}" if today else f", until {at.day} {at:%b %H:%M}"


def ask_readiness(door: str, seconds: float) -> tuple[dict | None, str, float | None]:
    """The door's reading of this machine; else None, why there is none, and how long to pause before asking again,
    None where another answer is not to be expected."""
    try:
        status, answer = within(seconds, lambda: ask("GET", f"{door}/steering/readiness", timeout=seconds))
    except Unanswered as e:
        if not e.status:
            return None, f"2mw2lt did not answer ({e})", 0.0
        said = str(e) if str(e).startswith(str(e.status)) else f"{e.status} ({e})"
        return None, f"2mw2lt answered {said}", e.after or 0.0
    except (Stop, Exception) as e:  # nothing here ends an install that is otherwise done
        return None, f"2mw2lt could not be asked: {e or type(e).__name__}", None
    if status == 404:
        return None, "2mw2lt gave no answer about it (404)", None
    if status != 200:
        named = answer.get("refused") or answer.get("code") or answer.get("error")
        said = " ".join(str(answer[k]) for k in ("title", "detail") if answer.get(k))
        return None, f"2mw2lt refused to say ({status}{f', {named}' if named else ''})" + (f": {said}" if said else ""), None
    if not is_reading(answer):
        return None, "2mw2lt's answer is not one this version of the install can read", None
    return answer, "", 0.0


def wait_for_readiness(door: str, console: str) -> dict:
    """Whether a worker can start on this machine, as the door last answered within `READY_WAIT`, said line by line.
    The machine's accounts arrive after its first report, so what is in the way is said once it has stood unchanged, and
    a failure to read is said as itself, never as the answer before it. Nothing here ends the install."""
    began = time.monotonic()
    deadline, got, since, why, waiting = began + READY_WAIT, None, began, "2mw2lt did not answer (timeout)", False
    say("installed", f"2mw2lt is installed here. Your desk, this workspace's page in 2mw2lt: {door}")
    while (left := deadline - time.monotonic()) > 0:
        answer, why, pause = ask_readiness(door, min(READY_ASK, left))
        now = time.monotonic()
        if answer != got:
            got, since = answer, now
        if got is None and pause is None:
            break
        state = got["worker"]["state"] if got else ""
        stands = state == "blocked" or bool(got and got["worker"].get("waits"))
        if state == "ready" or stands and now - since >= SETTLED:
            return say_readiness(got, door, console)
        if not waiting:
            say("", "checking whether it can start work on this machine, two minutes at most…")
            waiting = True
        sleep(max(0.0, min(max(READY_POLL, pause or 0.0), deadline - now)))
    if got is None:
        got = {"host": "", "worker": {"state": "unknown", "blocks": [], "why": why}, "reviews_off": []}
    elif stands:
        got = {**got, "worker": {"state": "unknown", "blocks": [], "why": "what this machine tells 2mw2lt was still changing"}}
    return say_readiness(got, door, console)


def say_readiness(got: dict, door: str, console: str) -> dict:
    """The reading in lines, what is in the way and what to do about it, and the reading with each block's link."""
    worker = got["worker"]
    if worker["state"] == "ready":
        say("ready", f"{WORKER} can start on this machine now")
    elif wait := worker.get("waits"):
        say("waits", f"{WORKER} would wait on this machine for now: {wait['said']}{until(wait.get('until'))}")
        say("", f"that ends by itself; your desk shows whether a worker can start: {door}")
    elif worker["state"] == "unknown":
        say("not known", f"whether {WORKER} can start on this machine: {worker.get('why') or '2mw2lt gave no reason'}")
        say("", f"the install itself is done; your desk shows the answer once there is one: {door}")
    ways: set[str] = set()

    def tell(blocks: list, head: str, first: str, then: str, rest: str) -> None:
        for i, block in enumerate(blocks):
            link = {"machine-owner": f"{console}/settings/machine/{got.get('host')}", "account": door}.get(block.get("lifts"))
            if link:
                block["link"] = link
            say(head, (then if i else first) + block["said"] + rest)
            way = f"{block.get('fix') or ''}{f': {link}' if link else ''}".removeprefix(": ")
            if way and way not in ways:
                ways.add(way)
                say("", way)
    tell(worker["blocks"], "not ready", f"{WORKER} cannot start on this machine yet: ", "and also: ", "")
    if worker["blocks"]:
        say("", f"after that, your desk shows whether anything is still in the way: {door}")
    # What its owner keeps from reviews here is a choice of theirs, and another machine may judge them.
    tell(got["reviews_off"], "kept off", "", "", "; workers run without them")
    return got


def serves(view: dict) -> str | None:
    """The repository the door's workspace serves, as its authorities view names it."""
    rows = view.get("authorities")
    return rows[0].get("repo") if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict) else None


def opened(view: dict) -> str | None:
    """The uuid of the workspace the door opens, as its authorities view names it."""
    rows = view.get("authorities")
    got = rows[0].get("workspace_id") if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict) else None
    return got if is_uuid(got) else None


def agent_answers(port: int, root: Path) -> bool:
    """Whether the agent on `port` serves this workspace, among however many it serves; False
    when nothing listens there. Anything else on the port is a stop naming what answered."""
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/status")
        with door_mod.send(req, 3) as r:
            served = json.loads(r.read() or b"{}").get("workspaces")
    except urllib.error.HTTPError as e:
        if refused := door_mod.status_refused(e):
            raise Stop(f"the agent on 127.0.0.1:{port} refused to say which workspaces it serves: {refused}") from None
        raise Stop(f"127.0.0.1:{port} answered {e.code} to /status, which this machine's 2mw2lt agent "
                   f"does not; stop what holds the port, then run install again") from None
    except urllib.error.URLError as e:
        if isinstance(e.reason, ConnectionRefusedError):
            return False
        raise Stop(f"the agent on 127.0.0.1:{port} did not answer ({_reason(e)}); "
                   f"its log is under {log_directory()}") from None
    except (TimeoutError, ConnectionError, http.client.HTTPException) as e:
        raise Stop(f"the agent on 127.0.0.1:{port} did not answer ({_reason(e)}); "
                   f"its log is under {log_directory()}") from None
    except (ValueError, AttributeError):
        served = None
    if not isinstance(served, list):
        raise Stop(f"127.0.0.1:{port} answers, but not as this machine's 2mw2lt agent; "
                   "stop what holds the port, then run install again")
    return any(Path(w).resolve() == root.resolve() for w in served)


def _gui_domain_missing() -> tuple[bool, str]:
    """Whether a fleet machine's service user (this run's `_service`) has no GUI domain, with what to
    add to a refusal when the print gave no answer. An SMAppService agent lives only in a login's GUI
    session, and a service user has no login, so launchctl answers every print under its missing
    domain with an error that is not 112/113. Any other install may be a login that is only logged
    out, whose registration returns with it, so its failed lookup stays unknown, as does a print
    that timed out or could not run (activate.appRegistered)."""
    if not _service:
        return False, ""
    domain = f"gui/{os.getuid()}"
    try:
        printed = subprocess.run([os.environ.get("STEERING_AGENT_LAUNCHCTL", "launchctl"), "print", domain],
                                 text=True, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"; printing {domain} said: {e}"
    return printed.returncode != 0, ""


def hosted_port() -> int | None:
    """The port of the agent 2mw2lt.app registered, as agent.env names it, or None where the app
    registered none. It has no job of its own, and the installer refuses any other port beside it
    (activate.hostedPort); both are read as the release installer reads them (activate.Lookup, port)."""
    if agentjob.init_system() == "systemd":
        return None
    target = f"gui/{os.getuid()}/{agentjob.HOSTED_LABEL}"
    unknown = f"whether 2mw2lt.app registered its agent cannot be told: launchctl print {target}"
    try:
        looked = subprocess.run([os.environ.get("STEERING_AGENT_LAUNCHCTL", "launchctl"), "print", target],
                                text=True, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Stop(f"{unknown}: {e}") from e
    if looked.returncode in (112, 113):
        return None
    if looked.returncode:
        missing, note = _gui_domain_missing()
        if missing:
            return None
        said = (looked.stderr.strip() or looked.stdout.strip())[-400:]
        raise Stop(f"{unknown} exited {looked.returncode}" + (f": {said}" if said else "") + note)
    settings = Path.home() / ".config" / "2mw2lt" / "agent.env"
    try:
        # Read as the agent reads it: bytes, so a stray byte elsewhere in the file costs nothing.
        lines = settings.read_bytes().decode(errors="surrogateescape").splitlines()
    except OSError as e:
        raise Stop(f"2mw2lt.app registered its agent, but {settings} cannot be read for its port: {e}") from e
    held = [pair[1] for pair in map(envfile._pair, lines) if pair and pair[0] == "STEERING_AGENT_PORT"]
    if not held or not held[-1]:
        raise Stop(f"2mw2lt.app registered its agent, but {settings} names no STEERING_AGENT_PORT: "
                   "open 2mw2lt.app, which writes it when it admits this Mac")
    if not re.fullmatch(r"[+-]?[0-9]+", held[-1]) or not 1 <= int(held[-1]) <= 65535:
        raise Stop(f"2mw2lt.app registered its agent, but the STEERING_AGENT_PORT {settings} names, "
                   f"{held[-1]!r}, is not a TCP port: correct it, or open 2mw2lt.app to admit this Mac again")
    return int(held[-1])


def machine_port() -> int:
    """The machine job's port, or a free listener port for its first install."""
    doc = agentjob.load(agentjob.job_path(agentjob.jobs_directory(Path.home()), agentjob.MACHINE_LABEL))
    if doc is None:
        hosted = hosted_port()
        if hosted is not None:
            return hosted
        # Keep the listener below the normal ephemeral range: outbound connections can otherwise
        # briefly claim its port while activation has the agent stopped.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            first = 20000 + probe.getsockname()[1] % 10000
        for offset in range(10000):
            candidate = 20000 + (first - 20000 + offset) % 10000
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                try:
                    listener.bind(("127.0.0.1", candidate))
                except OSError:
                    continue
                return candidate
        raise Stop("no free loopback port below the ephemeral range for the machine agent")
    named = str((doc.get("EnvironmentVariables") or {}).get("STEERING_AGENT_PORT") or "") if isinstance(doc, dict) else ""
    return int(named) if named.isdecimal() else int(DEFAULT_AGENT_PORT)


def live_sessions(port: int, root: Path) -> list[str] | None:
    """The session names the agent on `port` holds or asserts reach for at `root`, or None where no
    agent answers: the sessions moving the served root away from `root` would strand, as the agent
    that serves them knows them (#10535). A port nothing listens on strands nothing. An agent that
    refuses to say is a stop, before anything is moved: what it would strand is not known."""
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/status")
        with door_mod.send(req, 3) as r:
            served = json.loads(r.read() or b"{}").get("served")
    except urllib.error.HTTPError as e:
        if refused := door_mod.status_refused(e):
            raise Stop(f"the agent on 127.0.0.1:{port} refused to say which sessions are live at {root}: {refused}; "
                       "nothing was moved") from None
        return None
    except (urllib.error.URLError, TimeoutError, ConnectionError,
            http.client.HTTPException, ValueError, AttributeError, OSError):
        return None
    one = served.get(str(root)) if isinstance(served, dict) else None
    if not isinstance(one, dict):
        return []
    names = set(one.get("held") or {}) | set(one.get("reached") or {})
    return sorted(str(n) for n in names if n)


def reads_beside(port: int, root: Path) -> bool | str:
    """Whether a caged brain at `root` can read what its workspace took in beside it, as the agent on `port` says, or why
    that is not known."""
    try:
        with door_mod.send(urllib.request.Request(f"http://127.0.0.1:{port}/status"), 3) as r:
            status = json.loads(r.read())
    except ValueError:
        return "this machine's agent answered what is not JSON"
    except urllib.error.HTTPError as err:
        return f"this machine's agent answered {err.code}"
    except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException, OSError) as err:
        return f"this machine's agent did not answer ({getattr(err, 'reason', None) or err or type(err).__name__})"
    if not isinstance(status, dict):
        return "this machine's agent answered no status"
    if "beside" not in status:
        return "this machine's agent does not say, as one older than this install does not"
    if isinstance(beside := status["beside"], dict) and str(root) not in beside:
        return f"this machine's agent says nothing of {root}"
    if not isinstance(beside, dict) or not isinstance(can := beside[str(root)], bool):
        return "this machine's agent answered it in a form this install does not know"
    return can


def served_elsewhere(where: Path, repo: str, mine: Path) -> list[tuple[str, Path]]:
    """The registry's entries serving `repo` from another checkout than `mine`, as (authority,
    root). A machine serves one root per workspace, so a second clone of a served repository
    re-points its own workspace's (#10535)."""
    others: list[tuple[str, Path]] = []
    if not where.exists():
        return others
    for path in sorted(where.glob("*.json")):
        try:
            entry = machine_workspaces.parse(path.read_text())
        except (ValueError, OSError):
            continue
        if machine_workspaces.same(entry.root, mine):
            continue
        if (origin_slug(entry.root) or "").lower() != repo.lower():
            continue
        others.append((path.stem, entry.root))
    return others


def refuse_nested(root: Path, repo: str) -> None:
    """Refuse a root inside, holding, or naming under another spelling, another workspace's root on this
    machine (stage 2 design S7): the outer workspace's brain and workers would read the inner one's
    `.env` and tokens. Left alone are only the entries this install's registry write replaces: one
    naming this root as it resolves, and one of the same repository keyed by the workspace this checkout
    is bound to, which that write re-points. An entry under another authority stays, so it is
    refused here, before any sign-in."""
    bound = checkout_binding.id_at(root)
    moving = {old.resolve() for key, old in served_elsewhere(machine_workspaces.directory(Path.home()), repo, root)
              if bound is not None and key == bound}
    for key, entry in registered():
        other = entry.root
        if other.resolve() == root.resolve() or other.resolve() in moving:
            continue
        named = f"workspace {key}" + (f" ({slug})" if (slug := origin_slug(other)) else "")
        if machine_workspaces.same(root, other):
            raise Stop(f"{root} is {other} under another spelling, which 2mw2lt serves for {named}: one folder "
                       f"cannot be two workspaces' roots; remove that registration, "
                       f"{machine_workspaces.directory(Path.home()) / (key + '.json')}, first")
        if machine_workspaces.holds(root, other):
            raise Stop(f"{root} holds {other}, which 2mw2lt serves for {named}: a workspace's folder cannot hold "
                       f"another's; move that checkout out of the folder, or run install.py uninstall in {other} first")
        if machine_workspaces.holds(other, root):
            raise Stop(f"{root} lies inside {other}, which 2mw2lt serves for {named}: a workspace's root cannot lie "
                       f"inside another's; move this checkout out of {other}, or run install.py uninstall in {other} first")


def refuse_stranding(root: Path, repo: str, chosen: bool) -> None:
    """Refuse, before any sign-in, a move of a served root with sessions live in it unless the person
    chose it (#10535): a re-point strands each session in the old checkout — the agent stops serving
    its root. Which workspace this install is admitted to is not known yet, so every one serving
    `repo` is asked, whatever the checkout is bound to."""
    moves = served_elsewhere(machine_workspaces.directory(Path.home()), repo, root)
    if chosen or not moves:
        return
    port = machine_port()
    for authority, old in moves:
        if live := live_sessions(port, old):
            raise Stop(f"this machine serves {repo} from {old}, where {len(live)} session{'s are' if len(live) > 1 else ' is'} "
                       f"live ({', '.join(live)}); installing here for workspace {authority} would move its served root "
                       f"to {root} and strand them. Let those sessions end first, or run install again with --move-root "
                       "to move the served root anyway, stranding them")


def say_moves(root: Path, authority: str, door: str) -> list[Path]:
    """Say every served root the registry write moves (#10535), which is what
    `machine_workspaces.replace` takes from another checkout: the entry under `authority`, and any
    other at `door`. Another workspace of the same repository keeps its root (#11467). The checkouts
    those entries served, for `drop_moved_grants`."""
    moves = [(key, e) for key, e in registered()
             if (key == authority or e.door == door.rstrip("/")) and not machine_workspaces.same(e.root, root)]
    if not moves:
        return []
    port = machine_port()
    for key, entry in moves:
        old = entry.root
        live = live_sessions(port, old)
        if live is None:
            say("machine", f"{key}: no agent answers on 127.0.0.1:{port}, so nothing it holds in {old} "
                           f"can be told live; moving the served root to {root}")
        elif live:
            say("machine", f"{key}: moving the served root from {old} to {root}, stranding its live "
                           f"sessions ({', '.join(live)})")
        else:
            say("machine", f"{key}: no session is live in {old}; moving the served root to {root}")
    return [path for _, e in moves
            for path in (e.root, *(m.path for m in (*(e.members or ()), *(e.around.members if e.around else ()))))]


def drop_moved_grants(left: list[Path]) -> None:
    """Take Codex's rule for each checkout a move left behind, where the launcher it names is gone: an
    uninstall at the new path computes the new path's rule, so nothing later would find the old one."""
    import codex_rules
    for old in left:
        if not Path(codex_rules.launcher(old)).exists() and codex_rules.remove(old):
            say("forge", f"removed Codex's rule for {old}, which has moved")


def _probe(release: Path, *argv: str) -> tuple[Path, subprocess.CompletedProcess] | None:
    """The release's own `2mw2lt` and its answer to `argv`, a probe that touches nothing; None
    when the release has no binary for this platform or it does not answer."""
    binary = agentjob.go_agent(release)
    if not binary.is_file() or not os.access(binary, os.X_OK):
        return None
    try:
        return binary, subprocess.run([str(binary), *argv], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None


def go_installer(release: Path) -> Path | None:
    """The release's own `2mw2lt` when it has `install` (#6919), which installs with no Python
    environment. It is probed as the Go updater probes a subcommand: run bare, one that has it
    refuses with its own usage line and exit 2, touching nothing."""
    found = _probe(release, "install")
    if found is None:
        return None
    binary, done = found
    return binary if done.returncode == 2 and done.stderr.strip().startswith("usage: 2mw2lt install ") else None


def go_uninstaller(release: Path) -> Path | None:
    """The release's own `2mw2lt` when it has `uninstall`. Run bare, the verb would act, so it is
    probed with `--help`, which answers with its usage line; a release before the verb answers
    with the whole binary's usage instead."""
    found = _probe(release, "uninstall", "--help")
    if found is None:
        return None
    binary, done = found
    return binary if any(out.strip().startswith("usage: 2mw2lt uninstall ") for out in (done.stdout, done.stderr)) else None


def _ready(release: Path, sha: str | None = None) -> bool:
    """Whether `release` is the sha the door stated and can be installed as it is: its own Go
    installer, which is what `run_installer` requires. A built Python environment also passes,
    a layout older activations wrote; `run_installer` refuses one, so `release` re-fetches."""
    try:
        revision = (release / "REVISION").read_text().strip()
    except OSError:
        return False
    if sha is not None and revision != sha:
        return False
    return go_installer(release) is not None or (release / "steering" / ".venv" / "bin" / "python").exists()


def release(door: str) -> Path:
    """The agent release the workspace's door states (doc 147 §3–4), fetched with this machine's
    credential. A fetched part without its own Go installer is refused before it is placed —
    there is nothing else to install it with. It never re-points the machine's other agents:
    the one job written below is the only one touched. A release the machine already holds is
    kept only while it is the one the door states, or the door states none: one left by an
    earlier install would otherwise run its own, older installer."""
    base = agentjob.root(Path.home())
    try:
        active = (base / "current").resolve(strict=True)
    except OSError:
        active = None
    if active is not None and not (active.parent == (base / "releases").resolve() and _ready(active)):
        active = None
    status, target = call("GET", f"{door}/steering/agent/target")
    if status == 404:
        if active is not None:
            return active
        raise Stop("the workspace's door states no agent release; ask its operator to deploy one")
    if status != 200 or not selfupdate.valid(target):
        raise Stop(f"the workspace's door answered {status} for its agent release; run install again, "
                   "or ask the operator if it repeats")
    if active is not None and _ready(active, target["sha"]):
        return active
    found = base / "releases" / target["sha"]
    if not _ready(found, target["sha"]):
        say("agent", f"fetching agent release {target['sha'][:12]} from the workspace's door…")
        try:
            part = asyncio.run(selfupdate.fetch(_stream(door), door, target, base))
            require_installer(part)
            found = place(part, found)
        except (selfupdate.Refused, selfupdate.BuildFailed, OSError, urllib.error.URLError, tarfile.TarError) as e:
            raise Stop(f"the agent release could not be installed: {e}") from None
    agentjob.select(found, Path.home())
    settings = agentjob.settings(Path.home())
    if not settings.exists():
        settings.parent.mkdir(parents=True, exist_ok=True)
        spool.write_atomic(settings, "", mode=0o600)
    return found


def _stream(door: str):
    """`selfupdate.fetch`'s stream over this client's opener, which presents the machine's
    credential to the door."""
    class Body:
        def __init__(self, r):
            self.status_code, self._r = getattr(r, "status", None) or r.code, r
            self.headers = getattr(r, "headers", {})

        async def aiter_bytes(self):
            while chunk := await asyncio.to_thread(self._r.read, 1 << 16):
                yield chunk

    @contextlib.asynccontextmanager
    async def stream(path: str):
        req = urllib.request.Request(f"{door}{path}", headers={"X-Steering-Agent-Package-Pacing": "retry"})
        try:
            r = await asyncio.to_thread(door_mod.send, req, 300)
        except urllib.error.HTTPError as e:
            r = e
        try:
            yield Body(r)
        finally:
            r.close()
    return stream


def place(part: Path, release: Path) -> Path:
    """A fetched release that carries its own Go installer, renamed into place with nothing built."""
    if release.exists():  # a hand deploy staging it now: its build is not this one's to remove
        shutil.rmtree(part, ignore_errors=True)
        raise selfupdate.BuildFailed(f"{release} is being staged by another activation")
    part.rename(release)
    return release


def require_installer(installed: Path) -> Path:
    """The release's own `2mw2lt install`, or a Stop naming the probe that found none: a release
    without one has no installer, since releases carry no steering/ to fall back to (#6922)."""
    go = go_installer(installed)
    if go is None:
        raise Stop(f"the agent release at {installed} is not installable: its `2mw2lt` does not answer "
                   "`install` with its own usage line, so the release has no Go installer (#6919); "
                   "ask the workspace's operator to deploy a current release")
    return go


STALL = 120.0  # seconds without a word from the release's installer or uninstall that end the wait


def _relayed(argv: list[str], what: str, env: dict | None = None, relay_errors: bool = False) -> tuple[int, str]:
    """Run `argv`, relaying each line it prints as a continuation of the transcript, and answer its
    exit and what it said. Bounded by silence, not by total time (#9728): the wait ends only when it
    has said nothing for `STALL` seconds — a working run keeps saying where it is — and the Stop
    carries what it did say, since a run killed here may have written no log to point at. Its
    standard error is relayed too with `relay_errors`; otherwise it is only carried."""
    child = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    said: list[str] = []
    word = threading.Event()

    def read(stream, relay: bool) -> None:
        for line in stream:
            said.append(line)
            word.set()
            if relay:  # its progress voice, as a continuation of this transcript's step
                try:
                    say("", line.removeprefix("agent: ").rstrip())
                except Exception:  # the relay is cosmetic: a reader that died here would leave the
                    pass           # pipe undrained, and the run it blocks be killed as stalled

    readers = [threading.Thread(target=read, args=(stream, stream is child.stdout or relay_errors), daemon=True)
               for stream in (child.stdout, child.stderr)]
    for reader in readers:
        reader.start()
    quiet = time.monotonic()
    try:
        while True:
            if word.is_set():
                word.clear()
                quiet = time.monotonic()
            try:
                child.wait(timeout=max(0.0, STALL - (time.monotonic() - quiet)))
            except subprocess.TimeoutExpired:
                if word.is_set():
                    continue  # it spoke while we waited: the stall is measured from that word
                last = "".join(said).strip()[-400:]
                raise Stop(f"{what} has said nothing for {STALL:.0f}s"
                           f" ({f'last saying: {last}' if last else 'it had said nothing'})") from None
            else:
                break
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        for reader in readers:
            reader.join(timeout=STALL)  # the pipes close with the child; only its own children hold them
    return child.returncode, "".join(said)


def run_installer(installed: Path, root: Path, door: str, port: int) -> None:
    """The release's own installer — its `2mw2lt install` — so the job is written by the closure
    it will run rather than by this plugin's copy. A first install downloads the machine's whole
    tool kit, which takes as long as its link takes, so it is bounded by silence (_relayed)."""
    go = require_installer(installed)
    # The machine job's own port, so an install leaves the job as it is when it already runs.
    code, said = _relayed([str(go), "install", str(root), door], "the agent release's installer",
                          env={**os.environ, "STEERING_AGENT_PORT": str(port),
                               **({"STEERING_NO_GH_ACCOUNT": "1"} if _service else {})})
    if code:
        raise Stop(f"the agent release's installer failed: {said.strip()[-400:]}")


def ensure_agent(root: Path, authority: str, door: str) -> int:
    """The port of the machine's one agent, serving this workspace (doc 130). The workspace must
    already name `door` in its `.env`: the agent serves a registered workspace only then."""
    with wiring():
        if not any(key == authority and machine_workspaces.same(held.root, root) for key, held in registered()):
            raise Stop(f"{root} was uninstalled while this ran: run install again")
        return _agent_serving(root, door)


def _agent_serving(root: Path, door: str) -> int:
    port = machine_port()
    if agent_answers(port, root):
        # A fleet machine already serving this workspace otherwise runs no installer again. Its
        # tools are the installer's own first step, so when the JDK pin is absent the release's
        # installer is still the repair: the product, never a hand-placed runtime.
        # The release's own layout, host/ beside bin/, not this checkout's steering/host.
        runtime = agentjob.root(Path.home()) / "current" / "host" / "runtime-tools.sh"
        if _service and machine_jdk_missing(Path.home(), runtime):
            fetched = release(door)
            say("agent", "installing the machine's pinned JDK with its tools")
            run_installer(fetched, root, door, port)
            # The release's installer waits for its tools step and does not fail on it, so the pin
            # is read again: a rejoin that left the machine Gradle-incapable says so.
            if machine_jdk_missing(Path.home(), runtime):
                raise Stop("the machine's pinned JDK is still absent or does not run after the release's tools "
                           f"step; its log is under {log_directory()}. Run `install.py --machine-only` again "
                           "once the download works, or ask the seat.")
        write_agent_port(root, str(port))
        return port
    # The job is written by the installer of the release it runs, not by this plugin's copy.
    run_installer(release(door), root, door, port)
    write_agent_port(root, str(port))
    # The release's installer runs silent, so the wait names the step a run is in while it lasts.
    say("agent", f"waiting for the agent to answer on 127.0.0.1:{port}")
    end = time.monotonic() + 60
    while True:
        try:
            if agent_answers(port, root):
                return port
            why = None
        except Stop as e:  # an agent starting up may drop a connection before it serves
            why = e
        if time.monotonic() > end:
            raise why or Stop(f"the agent did not answer on 127.0.0.1:{port}; its log is under {log_directory()}")
        sleep(1)


def log_directory() -> Path:
    return agentjob.log_directory(Path.home())


def record(root: Path, door: str, authority: str) -> None:
    """`STEERING_DOOR` and the workspace's id, written once the machine is admitted, so a run
    stopped after that resumes there rather than signing in and admitting it again. The
    `STEERING_AUTHORITY` line an earlier install wrote is dropped: no client reads it."""
    env = root / ".env"
    lines = env.read_text().splitlines() if env.exists() else []
    lines = [line for line in lines if assigned(line)[0] not in ("STEERING_DOOR", "STEERING_AUTHORITY")]
    lines.append(f"STEERING_DOOR={door}")
    spool.write_atomic(env, "\n".join(lines) + "\n", mode=0o600)
    checkout_binding.bind(root, authority)
    os.environ["STEERING_DOOR"] = door


# What install and the agent write into a checkout, relative to its root, and where its sessions' worktrees
# go. A new one goes last: an agent of an older release reads the block up to the first it does not know.
# A rescue's `git add -A` in a repository that does not ignore them would commit each as a gitlink.
LOCAL_FILES = (".env", ".claude/settings.local.json", ".claude/.settings.local.json.lock", ".claude/steering-*",
               ".claude/worktrees", ".claude/session-markers", ".claude/seat-replies")
# What install itself writes under the steering pattern, which older installs listed one by one.
STEERING_FILES = (".claude/steering-launch.py", ".claude/steering-workspace", ".claude/steering-tokens",
                  ".claude/steering-titles")


EXCLUDE_MARK = "# 2mw2lt install: this machine's own files, never committed"


def _exclude_block(text: str) -> set[str]:
    """The LOCAL_FILES an exclude file names as this install's: those in its marked block, up to the
    first line that is not one of them; in a file an install wrote before the mark, those named bare."""
    lines = text.splitlines()
    if EXCLUDE_MARK in lines:
        block = []
        for line in lines[lines.index(EXCLUDE_MARK) + 1:]:
            if line.removeprefix("/") not in LOCAL_FILES + STEERING_FILES or not line.startswith("/"):
                break
            block.append(line)
    else:
        block = lines
    return {line[1:] for line in block if line.startswith("/") and line[1:] in LOCAL_FILES + STEERING_FILES}


def exclude_local(root: Path) -> None:
    """Install's files are this machine's, so a `git add -A` in a team's repository must not
    commit them: each goes in the clone's own exclude file, which is never pushed."""
    try:
        common = subprocess.run(["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, text=True, timeout=10, check=True).stdout.strip()
        exclude = Path(common) / "info" / "exclude"
        held = exclude.read_bytes().decode(errors="surrogateescape") if exclude.exists() else ""  # a person's own, in whatever bytes
        ours = [f"/{f}" for f in LOCAL_FILES]
        if _exclude_block(held) != set(LOCAL_FILES):
            # One marked block, which `uninstall --machine` reads as this install's: entries an older
            # install wrote bare are moved into it.
            written = {*ours, *(f"/{f}" for f in STEERING_FILES), EXCLUDE_MARK}
            rest = [line for line in held.splitlines() if line not in written]
            while rest and not rest[-1].strip():
                rest.pop()
            exclude.parent.mkdir(exist_ok=True)
            spool.write_atomic(exclude, ("\n".join([*rest, *([""] if rest else []), EXCLUDE_MARK, *ours]) + "\n").encode(errors="surrogateescape"),
                               mode=0o644)
    except (OSError, subprocess.SubprocessError) as e:
        raise Stop(f"could not keep install's files out of {root}'s commits: {e}") from None


def followed_door(where: Path, authority: str, root: Path, door: str) -> str:
    """The door a reinstall that verified `door` publishes for `root`: the one the registry entry for
    `authority` names now, when the agent moved the checkout to its workspace's current address while
    this ran (go-door-follows-address-design.md), and `door` otherwise. Read under the registry's lock."""
    try:
        entry = machine_workspaces.parse((where / f"{authority}.json").read_text())
    except (OSError, ValueError):
        return door
    if entry.door == door.rstrip("/") or not machine_workspaces.same(entry.root, root):
        return door
    say("machine", f"{root} moved to {entry.door}, its workspace's current address, while this ran; "
                   f"publishing it there, not at {door}")
    return entry.door


def follow(root: Path, door: str, view: dict) -> None:
    """The agent's move of `root` to its workspace's current address, asked now when the door this
    install recorded is a former one, whose authorities name another address
    (go-door-follows-address-design.md), so a person sees the move here rather than at the agent's next
    read. The publish takes the door it moved to (`followed_door`). Whatever it comes to is said, and
    none stops the install: the agent asks again on its own."""
    rows = view.get("authorities")
    address = rows[0].get("address") if isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict) else None
    if not isinstance(address, str) or not address or address == door_mod.split(door)[1]:
        return
    say("machine", f"{door} is a former address of the workspace, now {address}; asking the agent to move {root} there")
    code, said = run_follow(root)
    say("machine", said if code == 0 else f"not moved now: {said}; the agent asks again at its next read of the door")


def run_follow(root: Path) -> tuple[int, str]:
    """`2mw2lt follow root` by the machine's active agent release: its exit and what it said last."""
    try:
        active = (agentjob.root(Path.home()) / "current").resolve(strict=True)
    except OSError:
        return 1, "no agent release is active on this machine"
    try:
        # The agent's move waits out the launches already starting, up to half a minute, and the door.
        done = subprocess.run([str(agentjob.go_agent(active)), "follow", str(root)], capture_output=True, text=True,
                              timeout=150)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, f"the agent release's `2mw2lt follow` did not answer: {e}"
    if done.returncode == 2 and "2mw2lt follow" not in done.stderr:
        return 2, f"the agent release at {active} has no `follow`"
    lines = [line.strip() for line in (done.stdout + "\n" + done.stderr).splitlines() if line.strip()]
    return done.returncode, " ".join(lines) or f"`2mw2lt follow` exited {done.returncode} and said nothing"


def wire(root: Path, door: str, authority: str) -> None:
    """The door and id `record` writes, and what a session of any harness meets in the checkout: Claude's
    hook pack, the launcher every harness's commands name, and the enrolment tokens' directory."""
    import hooks
    exclude_local(root)
    record(root, door, authority)
    hooks.tokens_directory(root)
    hooks.hooks_install(root, local=False, workspace_id=authority)


def grant_codex(root: Path) -> None:
    """Codex's rule for a worker's own pull request writes, where this login has Codex: a rule reaches only a
    session started after it, so the first one here holds it too (connect refreshes it)."""
    import codex_rules
    if not codex_rules.path_for(root).parent.parent.is_dir():
        return
    try:
        say("forge", codex_rules.write(root).removeprefix("forge grant: "))
    except OSError as e:
        say("forge", f"grant not written, so Codex asks for each pull request write: {e}")


# A login gh lists as signed in can have a token this session cannot read, usually because over SSH
# a Mac's login keychain is closed to the session, and gh reports the token as absent (#14437). gh's
# own words are named beside it, since a login really signed out says the same: so the sentence is
# the usual reason and not the cause, and the remedy is where the token can be read. It is never
# `gh auth logout`, which took the person's own logins off their machine when a session followed
# the earlier one.
KEYCHAIN_CLOSED = "usually because a Mac's login keychain is closed to a session away from its screen"
UNLOCK = "unlock the login keychain in this shell (`security unlock-keychain`)"


@contextlib.contextmanager
def wiring():
    """One install writing at a time, or one uninstall, on this machine: what either writes is the registry and every
    checkout it names, and a run between the two would leave one without the other. The registry's own lock is
    taken within it and is the agent's too, which waits for a door an uninstall ends."""
    where = machine_workspaces.directory(Path.home())
    where.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(where, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            say("machine", "another install or uninstall is writing here; this one goes on when it ends")
            fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            stands = os.path.samestat(os.fstat(fd), os.stat(where))
        except FileNotFoundError:
            stands = False
        if not stands:
            raise machine_workspaces.Removed("2mw2lt was uninstalled from this machine meanwhile")
        yield
    finally:
        os.close(fd)


def placing(at: Path, install: Path | None = None) -> tuple:
    """What this machine's records make of a place: its binding, whose checkout it is, what is registered there, and the
    other workspaces it is in: those that name it as taken in, and the folders' that hold it, but the folder `install`,
    whose entry this run writes."""
    entries = registered()
    return (checkout_binding.id_at(at), local_workspace.named_served(at),
            [(key, held.members, held.around) for key, held in entries if machine_workspaces.same(held.root, at)],
            [key for key, held in entries if held.took(at) or held.members is not None and machine_workspaces.holds(held.root, at)
             and not (install and machine_workspaces.same(held.root, install))])


@contextlib.contextmanager
def writing(stood: dict[Path, tuple], *places: Path):
    """`wiring`, by an install of the first of `places` that has asked or waited since it read each into `stood` (`placing`): refused
    where another run has changed one, since what this one is about to write was decided on what it was."""
    with wiring():
        for at in places:
            if placing(at, places[0]) != stood[at]:
                raise Stop(f"{at} was installed or uninstalled by another run while this one was under way, so this one stopped: run install again")
        yield
        stood.update({at: placing(at, places[0]) for at in places})


def _named(said: dict[str, str]) -> str:
    """Each login with what was said of it: `ren (no oauth token found for github.com)`."""
    return "; ".join(f"{name} ({why})" for name, why in said.items())


def github_account(root: Path, repo: str, chosen: str | None = None, optional: bool = False) -> str | None:
    """The login a workspace pins. `optional` is install's: a machine gh is signed in to no account
    on, with none named, pins none, since a machine that only judges reviews clones with the App's
    tokens.

    A login whose token cannot be read in this session is passed over as one GitHub refuses is, and
    named (#14437); it stops the install only when no login this session can read reads `repo`, and
    the stop then says where the token can be read. The pin a workspace already recorded is kept
    when its own token cannot be read here: whether it reads `repo` was settled when it was
    recorded, and a login this session can read is no reason to replace it, since the session, not
    the login, is what cannot read the token."""
    try:
        names, refused, unreadable = ghauth.readable_accounts(repo)
    except ghauth.NoLogin as e:
        if not optional or chosen is not None:
            raise Stop(str(e)) from None
        say("github", "gh is signed in to no account, so none is pinned: reviews clone with the App's "
                      "tokens; for sessions, run `gh auth login`, then install again")
        return None
    except ghauth.NoIdentity as e:
        raise Stop(str(e)) from None
    held = machine_workspaces.at(root) if unreadable else None
    pinned = held.gh_account if held else None
    if pinned in unreadable and chosen in (None, pinned):
        say("github", f"kept the workspace's GitHub account {pinned}: gh could not read its token in this session "
                      f"({unreadable[pinned]}), {KEYCHAIN_CLOSED}")
        return pinned
    if not names:
        if unreadable:
            if refused:
                raise Stop(f"GitHub refused {repo} to {_named(refused)}; gh could not read the token for "
                           f"{_named(unreadable)} in this session, and no other signed-in login reads it; grant that "
                           f"access, or run the install at the Mac's screen, or {UNLOCK}, then install again")
            raise Stop(f"gh could not read the token for {_named(unreadable)} in this session, and no other signed-in "
                       f"login reads {repo}, {KEYCHAIN_CLOSED}; run the install at the Mac's screen, or {UNLOCK}, "
                       "then install again")
        if refused:
            raise Stop(f"GitHub refused {repo} to {_named(refused)}, and no other signed-in login reads it; grant that "
                       f"access, or run `gh auth login` with an account that can, then install again")
        raise Stop(f"no gh account can read {repo}; run `gh auth login` with an account that can, then install again")
    if unreadable and chosen not in unreadable:
        token = "its token" if len(unreadable) == 1 else "their tokens"
        say("github", f"passed over {', '.join(unreadable)}: gh could not read {token} in this session "
                      f"({'; '.join(unreadable.values())}), {KEYCHAIN_CLOSED}")
    if chosen is not None:
        if chosen in unreadable:
            raise Stop(f"gh could not read the token for {chosen} in this session ({unreadable[chosen]}), so it cannot be "
                       f"pinned from here; name one of {', '.join(names)} with --gh-account, or run the install at the "
                       f"Mac's screen, or {UNLOCK}")
        if chosen not in names:
            why = f" (GitHub refused it: {refused[chosen]})" if chosen in refused else ""
            raise Stop(f"{chosen} cannot read {repo}{why}; name one of {', '.join(names)} with --gh-account")
        return chosen
    held = held or machine_workspaces.at(root)
    if held and held.gh_account in names:
        return held.gh_account
    if len(names) == 1:
        return names[0]
    # The engine runs under an agent's shell, where no prompt can be answered.
    passed = (f"; gh could not read the token for {', '.join(unreadable)} in this session, so "
              f"{'it was' if len(unreadable) == 1 else 'they were'} not asked") if unreadable else ""
    raise Stop(f"several GitHub logins can read {repo}; name one with --gh-account: {', '.join(names)}{passed}")


# A repository as GitHub names one, `owner/name`, which a machine-only install is given.
REPO = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}/[A-Za-z0-9._-]{1,100}")


def login_home() -> Path:
    """This login's own home, as the account database names it, whatever `HOME` says."""
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def machine_only_refusal() -> str | None:
    """Why this login cannot be installed as a fleet machine's service user (doc 209 §4.1–4.3), or
    None. Everything the install writes goes under `HOME`, so a `HOME` that is not this login's own
    would put it in another person's home: `sudo -u` keeps the caller's on some machines."""
    if platform.system() != "Darwin":
        return f"a machine-only install sandboxes every launch in an APFS disk image, which only macOS makes, and this is {platform.system()}"
    if os.geteuid() == 0:
        return "it runs as root; run it as the service user (`sudo -H -u _2mw2lt …`), whose agent it installs"
    own = login_home()
    if Path.home().resolve() != own.resolve():
        return (f"HOME is {Path.home()}, and this login's home is {own}; run it with that home "
                "(`sudo -H -u <service user> …`), so nothing is written in another login's")
    return None


def machine_jdk_missing(home: Path, runtime_tools: Path) -> bool:
    """Whether the pinned JDK the agent's own tools step installs is absent or does not run under
    `home`, judged by the runtime script of the release whose installer would repair it. A platform
    the pin does not serve is not a reason to rerun the installer; a probe that cannot run is treated
    as missing, so the installer is given the repair."""
    env = {**os.environ,
           "RUNTIME_TOOLS": str(runtime_tools),
           "RUNTIME_TOOLS_HOME": str(home / ".local" / "share" / "2mw2lt-agent" / "tools")}
    probe = ('. "$RUNTIME_TOOLS" || exit 1; '
             'type jdk_pinned_here >/dev/null 2>&1 || exit 1; jdk_pinned_here || exit 0; '
             'java="$RUNTIME_TOOLS_HOME/jdk-$JDK_VERSION/Contents/Home/bin/java"; '
             '[ -x "$java" ] && "$java" -version >/dev/null 2>&1')
    try:
        done = subprocess.run(["/bin/bash", "-c", probe], env=env, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return True
    return done.returncode != 0


def served_root(repo: str) -> Path:
    """The served root of doc 209 §4.6: an empty repository under this home whose origin is
    `repo`'s https address, holding only what the agent reads there. Nothing is fetched into it: a
    launch clones from the machine's mirror. One already made for `repo` is kept, so a run resumes."""
    root = Path.home() / "served" / repo
    url = f"https://github.com/{repo}.git"
    if root.exists():
        if not (root / ".git").is_dir():
            raise Stop(f"{root} exists and is not a repository made by install; move it aside, then run install again")
        held = origin_slug(root)
        if (held or "").lower() != repo.lower():
            raise Stop(f"{root} names {held or 'no GitHub repository'} as its origin, not {repo}; "
                       "move it aside, then run install again")
        say("served", f"{root}")
        return root
    root.parent.mkdir(parents=True, exist_ok=True)
    for args in (["init", "-q", str(root)], ["-C", str(root), "remote", "add", "origin", url]):
        done = subprocess.run(["git", *args], capture_output=True, text=True, timeout=10)
        if done.returncode:
            raise Stop(f"could not make the served root at {root}: git {args[0] if args[0] != '-C' else args[2]} "
                       f"said {(done.stderr or done.stdout).strip() or done.returncode}")
    say("served", f"{root}, origin {url}")
    return root


# The commit identity a sandboxed launch's clone is given (machine/internal/sandbox.Clone): the
# served root's own user.name and user.email, which a service user has no global config to supply.
IDENTITY_KEYS = ("user.name", "user.email")


def identity_key(root: Path, key: str) -> str | None:
    """The value `git config --get key` reads in `root` — every scope and every include, as the
    launcher reads it — None where unset. A key set to nothing, or to blanks, is a value the launcher
    refuses and an unset key the installer would overwrite, so it stops here naming the key; so does
    a read git itself failed (#10239)."""
    try:
        done = subprocess.run(["git", "-C", str(root), "config", "--get", key], capture_output=True,
                              text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as e:
        raise Stop(f"could not read {key} in {root}: {e}") from None
    if done.returncode == 1 and not done.stderr.strip():
        return None
    if done.returncode:
        raise Stop(f"could not read {key} in {root}: git said {(done.stderr or done.stdout).strip() or done.returncode}")
    if not done.stdout.strip():
        raise Stop(f"{key} is set to nothing in {root}, and a launch refuses a blank one; set it with "
                   f"`git -C {root} config {key} <value>` or remove it with `git -C {root} config --unset-all {key}`, "
                   "then run install again")
    return done.stdout.strip()


def served_identity(root: Path) -> list[str]:
    """The identity keys `root` lacks, read as the launcher reads them, so the installer and the
    launcher cannot disagree on what is configured."""
    return [key for key in IDENTITY_KEYS if identity_key(root, key) is None]


def noreply_identity(access: dict, console: str) -> dict[str, str]:
    """The commit identity coordination's access answer names the sign-in as: the login, and its
    GitHub noreply address `<id>+<login>@users.noreply.github.com`, which carries no one's own email.
    Each way the answer can fail to name one says so."""
    login = access.get("github_login")
    if not login:
        raise Stop("this sign-in is not linked to a GitHub account, so it names no commit author; run install "
                   "again and approve it in a browser profile signed in to GitHub")
    if not isinstance(login, str) or not LOGIN.fullmatch(login):
        raise Stop(f"coordination named the sign-in's GitHub login {login!r}, which is not one; ask its operator")
    if "github_id" not in access:
        raise Stop(f"{console} does not say the sign-in's GitHub id, which its noreply address needs; it runs a "
                   "release before this plugin's, so ask its operator to update it")
    ident = access["github_id"]
    if isinstance(ident, bool) or not isinstance(ident, int) or ident < 1:
        raise Stop(f"coordination named the sign-in's GitHub id {ident!r} (login @{login}), which is not a positive "
                   "number; the account's id could not be read, so run install again, or ask the operator")
    return {"user.name": login, "user.email": f"{ident}+{login}@users.noreply.github.com"}


def give_identity(root: Path, missing: list[str], identity: dict[str, str]) -> None:
    """The keys `root` lacked, set from `identity` and no other: a usable value it held is kept."""
    for key in missing:
        try:
            done = subprocess.run(["git", "-C", str(root), "config", key, identity[key]], capture_output=True,
                                  text=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as e:
            raise Stop(f"could not set {key} in {root}: {e}") from None
        if done.returncode:
            raise Stop(f"could not set {key} in {root}: git said {(done.stderr or done.stdout).strip() or done.returncode}")
    # Read back rather than naming `identity`: a key the root kept is announced as what the launcher's
    # own read will find, not as the approver's value it was never given.
    say("identity", f"{root} commits as {identity_key(root, 'user.name')} <{identity_key(root, 'user.email')}>")


def repair_identity(console: str, root: Path, authority: str, missing: list[str], scope: str,
                    login: str | None) -> None:
    """A served root made before it was given an identity, given one on a fresh sign-in. The sign-in
    is trusted as the approver only where its account can select the workspace this root is bound to,
    so a browser profile that cannot reach it never becomes the Git author."""
    say("identity", f"{root} has no {' or '.join(missing)}; sign in to give it one")
    token = sign_in(console, scope, None, login, named=True)
    try:
        access = go_access(console, token)
        checked_login(access, login, login is not None)
        reaches = any(isinstance(w, dict) and str(w.get("workspace_id", "")).lower() == authority.lower()
                      for t in access["teams"] if isinstance(t, dict) for w in t.get("workspaces") or [])
        if not reaches:
            raise Stop(f"this sign-in cannot select the workspace {authority} that {root} serves, so it is not the "
                       "approver's; run install again and approve it as the account that admitted this machine, "
                       f"or set the identity yourself: `git -C {root} config user.name <name>` and "
                       f"`git -C {root} config user.email <email>`")
        give_identity(root, missing, noreply_identity(access, console))
    finally:
        end_session(console, token)


def sandboxed(home: Path) -> None:
    """`[sandbox] enabled = true` in this login's agent.toml, at the image size the settings name
    by default, so every launch the agent starts here is sandboxed from its first (doc 209 §4.3).
    The table is added to the file as written and the result parsed back, as `agentjob` adds a
    limit; a file that already turns sandboxing off, or that its readers refuse, is not rewritten."""
    import settings
    path = agentjob.tunables(home)
    try:
        text = path.read_text()
    except FileNotFoundError:
        text = ""
    try:
        existing = tomllib.loads(text)
        settings.validate(existing)
    except (tomllib.TOMLDecodeError, ValueError) as e:
        raise Stop(f"{path} cannot be read as the agent's settings ({e}); fix it, then run install again") from None
    table = existing.get("sandbox")
    if table is not None:
        if table.get("enabled") is not True:
            raise Stop(f"{path} has a [sandbox] table that does not turn sandboxing on, and a machine-only "
                       "install sandboxes every launch; set `enabled = true` there, then run install again")
        say("sandbox", f"on, images of {table.get('image_gib', settings.SANDBOX_IMAGE_GIB)} GiB ({path})")
        return
    added = f"[sandbox]\nenabled = true\nimage_gib = {settings.SANDBOX_IMAGE_GIB}\n"
    base, text = (existing, f"{text.rstrip()}\n\n{added}") if text.strip() else ({"schema": 1}, f"schema = 1\n\n{added}")
    wanted = {**base, "sandbox": {"enabled": True, "image_gib": settings.SANDBOX_IMAGE_GIB}}
    if tomllib.loads(text) != wanted:
        raise Stop(f"{path}: the [sandbox] table cannot be added to it as written; add "
                   f"`[sandbox] enabled = true` by hand, then run install again")
    agentjob.write(path, text.encode())
    say("sandbox", f"on, images of {settings.SANDBOX_IMAGE_GIB} GiB ({path})")


PLUGIN = "2mw2lt@2mw2lt"
MARKETPLACE = ("2mw2lt", "endario/2mw2lt")  # its name in known_marketplaces.json, and its source


def _claude_json(claude_home: Path, name: str) -> dict:
    """One of the Claude home's JSON files, `{}` where it is absent, unreadable or not an object."""
    try:
        doc = json.loads((claude_home / name).read_text())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def plugin_installed(claude_home: Path) -> bool:
    """Whether `claude_home`'s install record names a record for the plugin. A shape that is not an
    object of lists counts as absent, as Go's accounts.PluginInstalled reads it."""
    plugins = _claude_json(claude_home, "plugins/installed_plugins.json").get("plugins")
    records = plugins.get(PLUGIN) if isinstance(plugins, dict) else None
    return isinstance(records, list) and bool(records)


def plugin_loads(claude_home: Path) -> bool:
    """Whether `claude_home` holds the plugin's install record and the setting that loads it, the
    two the agent's launch check reads (launchready.Runs)."""
    enabled = _claude_json(claude_home, "settings.json").get("enabledPlugins")
    return plugin_installed(claude_home) and isinstance(enabled, dict) and enabled.get(PLUGIN) is True


def marketplace_source(entry: object) -> str | None:
    """The repository a known_marketplaces.json entry names as its source, `owner/name`, or the url
    it names where that is not GitHub's; None for an entry that names neither."""
    source = entry.get("source") if isinstance(entry, dict) else None
    if not isinstance(source, dict):
        return None
    repo, url = source.get("repo"), source.get("url")
    if isinstance(repo, str) and repo:
        return repo
    if isinstance(url, str) and url:
        found = re.fullmatch(r"https://github\.com/([^/]+/[^/]+?)(?:\.git)?/?", url)
        return found.group(1) if found else url
    return None


def added_plugin_record(home: Path) -> Path:
    """What this install added to the service user's Claude home, which `uninstall --machine` takes
    out again and nothing else: a person's own marketplace or plugin there is never ours to remove."""
    return home / ".config" / "2mw2lt" / "service-plugin.json"


def _record_added(home: Path, **added: bool) -> None:
    path = added_plugin_record(home)
    try:
        held = json.loads(path.read_text())
    except (OSError, ValueError):
        held = {}
    held = held if isinstance(held, dict) else {}
    held.update({k: True for k, v in added.items() if v})
    path.parent.mkdir(parents=True, exist_ok=True)
    spool.write_atomic(path, json.dumps(held))


def service_plugin(home: Path) -> None:
    """The service user's own Claude home loads the 2mw2lt plugin: each token launcher's home
    shares it from there, and nobody runs /2mw2lt:install inside Claude on a fleet machine."""
    claude_home = home / ".claude"
    if plugin_loads(claude_home):
        say("plugin", f"{PLUGIN} ({claude_home})")
        return
    claude = shutil.which("claude")
    if claude is None:
        raise Stop("this login has no Claude Code CLI (claude) on PATH, and its Claude home must load the 2mw2lt "
                   "plugin; install Claude Code as this user, then run install again")
    env = {**os.environ, "CLAUDE_CONFIG_DIR": str(claude_home)}
    known = _claude_json(claude_home, "plugins/known_marketplaces.json")
    name, repo = MARKETPLACE
    held = marketplace_source(known.get(name))
    # A marketplace of the name that comes from elsewhere is not ours to replace or to install from.
    if held is not None and held.lower() != repo.lower():
        raise Stop(f"{claude_home} already has a marketplace named {name}, and it comes from {held}, not {repo}; "
                   f"remove it with `CLAUDE_CONFIG_DIR={claude_home} claude plugin marketplace remove {name}` as this "
                   "user, then run install again")
    adds = name not in known or held is None
    # What was there before is a person's: only what this run adds is recorded for the decommission.
    had_plugin = plugin_installed(claude_home)
    steps = [["plugin", "marketplace", "add", repo]] if adds else []
    for args in [*steps, ["plugin", "install", PLUGIN, "--scope", "user"]]:
        try:
            done = subprocess.run([claude, *args], capture_output=True, text=True, timeout=300, env=env)
        except subprocess.TimeoutExpired:
            raise Stop(f"`claude {' '.join(args)}` did not finish in 300s; run it as this user, then run install again") from None
        if done.returncode:
            said = (done.stderr or done.stdout).strip()[-400:] or f"exit {done.returncode}"
            raise Stop(f"`claude {' '.join(args)}` refused: {said}; run it as this user, then run install again")
        _record_added(home, marketplace=args[1:3] == ["marketplace", "add"], plugin=args[1] == "install" and not had_plugin)
    if not plugin_loads(claude_home):
        raise Stop(f"`claude plugin install {PLUGIN}` finished, and {claude_home} still does not load it; run "
                   f"`claude plugin enable {PLUGIN}` as this user, then run install again")
    say("plugin", f"{PLUGIN} installed ({claude_home})")


def hook_python() -> None:
    """The `python3` the wired hooks run meets the floor before any work starts (#9888): the hook
    commands name it bare, so PATH's interpreter — not the one running install — is what install
    checks."""
    found, exe = python_floor.on_path()
    if found is None or tuple(found[:2]) < python_floor.NEEDS:
        raise Stop(python_floor.path_why(found, exe, "run install again"))
    say("python", f"{exe} ({'.'.join(str(v) for v in found)})")


def install(root: Path | None, team: str | None = None,
            gh_account: str | None = None, invite: str | None = None, login: str | None = None,
            machine: str | None = None, move_root: bool = False, door_named: str | None = None,
            tracks: bool = False, cloned: bool = False) -> int:
    """`machine`, an `owner/name`, installs this login as a fleet machine's service user (doc 209)
    in place of a checkout at `root`: the served root is made here, and no GitHub login is read.
    The login was only ever the sign-in's hint and the registry's pin for a full host's sessions;
    the machine is admitted on the console sign-in its approver gives, as any machine is."""
    # A direct call, as the guards make, starts its transcript afresh — not off the import-time clock.
    global _at, _at_line, _service
    _at, _at_line, _service = "", time.monotonic(), machine is not None
    if machine is not None:
        if why := machine_only_refusal():
            raise Stop(f"this login cannot be installed machine-only: {why}")
    hook_python()
    console = platform_url()
    same_platform(door_named, console)
    unnamed: list[str] = []  # the identity keys a machine-only install's served root still lacks
    if machine is not None:
        root = served_root(machine)
        # Read before anything is written, so a value the launcher would refuse stops the run early.
        unnamed = served_identity(root)
        sandboxed(Path.home())
        service_plugin(Path.home())
    import install_folder
    with wiring():
        if machine is None:
            install_folder.checkout_of(sys.modules[__name__], root, "install")
        stood = {root: placing(root)}
    repo = repository(root)
    say("repository", repo)
    refuse_nested(root, repo)
    refuse_stranding(root, repo, move_root)
    name = None if machine is not None else github_account(root, repo, gh_account, optional=True)
    # The approval page shows a service user as one (device-code.ts SERVICE_MARK), so its approver
    # knows a fleet machine is asking, not a person's own login.
    label = f"{socket.gethostname().split('.')[0]} as {getpass.getuser()}" + (" (service user)" if machine is not None else "")
    bound = checkout_binding.id_at(root)
    # A door the cut left no route for, `/w/<alias>` in the checkout's `.env`, opens nothing, so
    # nothing is asked of it: the checkout is admitted again at its address, as a new one is, and
    # that door, with its credential, is let go of once it is (go-alias-removal-design.md, "The door
    # rewrite"). It is the recovery path for a machine that was offline until the cut.
    alias = recorded_alias(root)
    door = recorded_door(root, bound) if bound and alias is None else None
    if door is not None and retired(door):
        alias, door = door, None
    owned = owned_doors(root)
    move = moving(root)
    if (resumed := journaled_destination(move, door, repo)) is not None:
        say("machine", f"resuming the admission this machine recorded at {resumed[0]}")
        door, view = resumed
    else:
        view = authorities(door) if door else None
    if view is not None and view.get("coordination") is True and bound not in (opened(view), view.get("primary")):
        # A checkout still bound to its alias at an address door this machine's credential opens, and
        # registered on this machine at that door or at its alias door, is one an alias install or
        # the door rewrite stopped part-way through: it is bound to the uuid in place. The repository
        # is checked below, before anything is written.
        # A journal naming this door is this machine's own record of the move to it, which vouches for a
        # binding to another workspace's uuid as for an alias: the repository is checked below.
        vouched = move is not None and move["door"] == door.rstrip("/")
        if (is_uuid(bound) and not vouched) or opened(view) is None or not (
                registrations(root, door) or any(retired(d) for d in owned) or vouched):
            # A door by address is checked here, by the uuid its authorities view names (checked_door).
            raise Stop(f"{root} is bound to {bound}, and its door {door} opens {opened(view) or view.get('primary')}; "
                       f"run `install.py uninstall` here, then install again")
        say("machine", (f"{root} is bound to {bound}, which no answer names since the alias cut; binding it"
                        if bound else f"{root} is bound to nothing yet; binding it") + f" to {opened(view)}, which its door {door} opens")
    if view is not None and ((other := serves(view)) or "").lower() != repo.lower():
        # Before any write: a checkout whose origin moved would otherwise keep reporting to the
        # workspace of the repository it came from (#2618). GitHub reads a name in any case.
        raise Stop(f"{root} is bound to {bound}, which serves {other or 'no repository it names'}, and its "
                   f"origin is {repo}; run `install.py uninstall` here, then install again")
    if door_named is not None and view is not None and view.get("coordination") is True:
        view = held_view(door_named, door, view)
    # A coordination door answering on this machine's credential has admitted it: the run goes on
    # to the hooks and the agent, as after a first admission below. A checkout the incumbent's door
    # serves moves to coordination: admitted there as a first install is, and the incumbent's door
    # let go of on this machine.
    moved = view is not None and view.get("coordination") is not True
    # The doors this checkout was bound to before this run, which a move lets go of once Go holds it.
    # A checkout moving off the incumbent's door lets go of that door too: it is the one being left,
    # not coordination's, and its credential and registration would otherwise stay on this machine.
    # The incumbent is a door this run's own credential opened, which serves the repository below, so it
    # is let go of whether or not a registry entry names it: a Python silo never registered one.
    priors = [d for d in dict.fromkeys([*owned, *([door] if moved and door else [])]) if moved or d != door]
    left, kept_doors = False, []
    if moved:
        say("platform", f"moving {bound} from {door} to coordination")
        view = None
    if alias is not None and view is None:
        say("machine", f"{alias} is {'the workspace' + chr(39) + 's alias door' if door_mod.alias_door(alias) else 'on ' + RETIRED_HOST}, "
                       "which no longer answers; admitting this machine at its address")
        if alias not in owned:
            say("machine", f"{alias}: its credential kept, as no registration of this machine's shows it is this checkout's")
    reinstalled = False
    if view is None:
        # A new admission needs the fingerprint. Check before asking anyone to approve (#14302).
        try:
            credential.hardware_identity()
        except credential.NoCredential as e:
            raise Stop(str(e)) from None
        # The workspace's GitHub login is the account the person most likely signs in as (#3954). With no
        # invitation to decide it, the account that signs in decides the team the workspace lands in, so
        # the approval page refuses any other: a team of another account's is chosen with --login.
        named = login is not None or invite is None
        # --team rides the scope so the approval page names the team, not a guess (#9989), and --door's
        # address so it offers only an account that can reach that workspace (#14931).
        token = sign_in(console, f"install {repo} on {label}" + (f" in team {team}" if team else "")
                        + (f" at {door_mod.split(door_named)[1]}" if door_named else ""),
                        invite, login or name, named=named)
        try:
            access = go_access(console, token)
            checked_login(access, login or name, named)
            # Named before admission, written after it: a sign-in that cannot admit leaves the root bare.
            author = noreply_identity(access, console) if unnamed else {}
            door, authority, team_id, owner = admit_on_go(console, token, access, repo, team, door_named, bound)
            with writing(stood, root):
                if unnamed:
                    give_identity(root, unnamed, author)
                begin_move(root, door, priors)
                record(root, door, authority)
            say("machine", f"this machine is admitted to {authority}")
            wait_for_go_grant(console, door, token, team_id, repo, owner)
            with writing(stood, root):
                left, kept_doors = let_go(priors, authority, door, root)
        finally:
            end_session(console, token)
    else:
        reinstalled = True
        # The recorded door is this workspace's address (checked_door); the checkout is bound to its
        # uuid, which the registry and the hooks key by.
        authority = opened(view)
        if authority is None:
            raise Stop(f"the workspace's door {door} names no workspace_id in its authorities; it runs a "
                       "release before the alias window, so ask its operator")
        # A run that stopped at the grant recorded the door first, so the grant is checked again here.
        if isinstance(view.get("installation"), dict):
            wait_for_door_grant(door, console, repo)
        else:
            say("github", f"the workspace's door does not say whether the App reaches {repo}: it runs a release "
                          "before this plugin's, so this run cannot check the grant")
        with writing(stood, root):
            if priors and move is None:
                # Written before the old doors go: a stop before the binding is durable leaves a checkout bound
                # to its alias, which only this record shows an install of this machine's was moving.
                begin_move(root, door, priors)
            left, kept_doors = let_go(priors, authority, door, root)
        if machine is not None and unnamed:
            repair_identity(console, root, authority, unnamed, f"install {repo} on {label}", login)
    # The .env and the entry are published under the registry's lock, which the agent's move of a
    # checkout to its workspace's current address holds too: a reinstall that verified the door the
    # move left publishes the door the move took it to, never the old one over it.
    # Before the lock, which the agent's move takes.
    if reinstalled:
        follow(root, door, view)
    # Said before the lock: it asks the agent which sessions each moved root holds.
    moved_from = say_moves(root, authority, door)
    where = machine_workspaces.directory(Path.home())
    with writing(stood, root):
        with machine_workspaces.locked(where):
            if reinstalled:
                door = followed_door(where, authority, root, door)
            # Any entry of this root's, however it spells it and whoever else names its door; a folder's first,
            # whose members are kept: without them its root would be served as a checkout. A checkout's keeps what
            # its workspace took in beside it, spelled as its root was.
            held = min((e for _, e in registered() if machine_workspaces.same(e.root, root)),
                       key=lambda e: (e.members is None, e.around is None), default=None)
            wire(root, door, authority)
            machine_workspaces.replace_locked(where, authority, machine_workspaces.Entry(
                held.root if held and held.around else root.resolve(), door, held.capability_file if held else None, held.port if held else None, name,
                tuple(dataclasses.replace(m, path=root.resolve() / m.path.relative_to(held.root)) for m in held.members)
                if held and held.members is not None else None, held.skipped if held else (), held.around if held else None))
        say("hooks", "written")
        grant_codex(root)
        drop_moved_grants(moved_from)
        machine_workspaces.poke()
        finish_move(root, kept_doors)
    port = ensure_agent(root, authority, door)
    say("agent", f"serving {authority} on 127.0.0.1:{port}")
    if machine is None:
        hydrate_lfs(root, cloned)
    if machine is not None:
        # A fleet machine drafts no lanes: they are the repository's, from a checkout of it.
        print(json.dumps({"workspace": authority, "door": door, "port": port, "root": str(root)}))
        return 0
    if left:
        say("sessions", "each session on this checkout runs /2mw2lt:connect again: its enrolment was the old door's")
    source = tracks_source(root, repo)
    missing = not (root / source).exists()
    # Lanes are drafted only when asked for (doc 174, the owner's ruling of 2026-12-13); a repository
    # that holds a tracks document keeps it either way, and the board reads it as it always did.
    say("tracks", (f"missing {source}" if missing else f"{source}") + ("" if tracks else "; not asked for, so none drafted"))
    readiness = wait_for_readiness(door, _origin(door))
    print(json.dumps({"workspace": authority, "door": door, "port": port, "tracks": source,
                      "tracks_missing": missing, "tracks_asked": tracks, "readiness": readiness}))
    return 0


# --- the lanes the person accepted, merged and synced (doc 174 §2–3)

LANES_BRANCH = "2mw2lt/tracks"
METHODS = (("allow_squash_merge", "squash"), ("allow_merge_commit", "merge"), ("allow_rebase_merge", "rebase"))
SYNC_WAIT = 120.0


def gh(args: list[str], token: str) -> tuple[bool, str]:
    """`gh` as the workspace's login: (whether it succeeded, what it printed or why it refused)."""
    try:
        done = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "GH_TOKEN": token})
    except subprocess.TimeoutExpired:
        return False, "gh did not answer in 60s"
    except OSError as e:
        return False, f"gh could not run: {e.strerror or e}"
    said = (done.stdout if done.returncode == 0 else done.stderr or done.stdout).strip()
    return done.returncode == 0, said


def gh_state(args: list[str], token: str) -> dict:
    """A pull request's state, or {} when gh could not say: once a merge was asked for, what
    was asked is reported whether or not GitHub then answers."""
    ok, said = gh(args, token)
    try:
        got = json.loads(said) if ok else {}
    except ValueError:
        got = {}
    return got if isinstance(got, dict) else {}


def gh_json(args: list[str], token: str) -> object:
    ok, said = gh(args, token)
    if not ok:
        raise Stop(f"gh {' '.join(args[:2])} refused: {said.splitlines()[-1] if said else 'no reason given'}")
    try:
        return json.loads(said or "null")
    except ValueError:
        raise Stop(f"gh {' '.join(args[:2])} answered something that is not JSON") from None


def lanes_plan(root: Path, repo: str, token: str) -> dict:
    """The open pull request from the repository's own `2mw2lt/tracks`, and how it would merge."""
    listed = gh_json(["pr", "list", "-R", repo, "--head", LANES_BRANCH, "--state", "open",
                      "--json", "number,url,headRefOid,isCrossRepository"], token)
    # A fork's branch of the same name is not the lanes the person drafted here.
    own = [p for p in listed or [] if isinstance(p, dict) and not p.get("isCrossRepository")]
    if not own:
        raise Stop(f"{repo} has no open pull request from {LANES_BRANCH}; draft the lanes again")
    pr = own[0]
    local = subprocess.run(["git", "-C", str(root), "rev-parse", "-q", "--verify", f"refs/heads/{LANES_BRANCH}"],
                           capture_output=True, text=True, timeout=10).stdout.strip()
    if local and local != pr["headRefOid"]:
        raise Stop(f"pull request #{pr['number']} holds {pr['headRefOid'][:12]}, not the lanes committed here "
                   f"({local[:12]}); push {LANES_BRANCH}, then run this again")
    settings = gh_json(["api", f"repos/{repo}"], token)
    settings = settings if isinstance(settings, dict) else {}
    method = next((m for key, m in METHODS if settings.get(key)), None)
    if method is None:
        raise Stop(f"{repo} allows no merge method gh can use")
    return {"pr": pr["number"], "url": pr["url"], "head": pr["headRefOid"], "method": method,
            "auto": bool(settings.get("allow_auto_merge"))}


def merge_refusal(state: dict, said: str) -> tuple[str, bool]:
    """Why GitHub would not merge, in the person's words, and whether it is only a check still
    running, the one refusal that passes without a person."""
    if state.get("reviewDecision") in ("REVIEW_REQUIRED", "CHANGES_REQUESTED"):
        return "the repository requires an approving review first", False
    if state.get("mergeable") == "CONFLICTING" or state.get("mergeStateStatus") == "DIRTY":
        return "it conflicts with the default branch", False
    checks = [c for c in state.get("statusCheckRollup") or [] if isinstance(c, dict)]
    failed = any(c.get("conclusion") in ("FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED")
                 or c.get("state") in ("FAILURE", "ERROR") for c in checks)
    running = any(c.get("status") not in (None, "COMPLETED") or c.get("state") in ("PENDING", "EXPECTED")
                  for c in checks)
    if failed:
        return "a check failed", False
    if running and state.get("mergeStateStatus") == "BLOCKED":
        return "a required check is still running", True
    last = said.splitlines()[-1] if said else "no reason given"
    return f"GitHub refused it: {last.removeprefix('X ').strip()}", False


def merge_lanes(repo: str, plan: dict, token: str) -> dict:
    """Merge the lanes the person accepted, never with `--admin`: a protected branch's rule is the
    team's. A merge waiting on a running check is set to merge itself where the repository allows."""
    n, method = str(plan["pr"]), f"--{plan['method']}"
    ok, said = gh(["pr", "merge", n, "-R", repo, method, "--match-head-commit", plan["head"]], token)
    if not ok:
        state = gh_state(["pr", "view", n, "-R", repo, "--json",
                          "reviewDecision,mergeable,mergeStateStatus,statusCheckRollup"], token)
        reason, running = merge_refusal(state, said)
        say("lanes", f"#{n} was not merged: {reason}")
        if not (running and plan["auto"]):
            return {"merged": False, "reason": reason}
        ok, said = gh(["pr", "merge", n, "-R", repo, method, "--auto", "--match-head-commit", plan["head"]], token)
        if not ok:
            reason = f"{reason}, and it could not be set to merge itself: {merge_refusal({}, said)[0]}"
            say("lanes", f"#{n} {reason}")
            return {"merged": False, "reason": reason}
    state = {}
    for _ in range(3):
        state = gh_state(["pr", "view", n, "-R", repo, "--json", "state,mergeCommit"], token)
        if state:
            break
        sleep(POLL)
    if not state:
        say("lanes", f"#{n} was sent to merge, and GitHub did not say whether it landed")
        return {"merged": False, "reason": "GitHub did not say whether it merged", "queued": True}
    if state.get("state") != "MERGED":
        say("lanes", f"#{n} merges itself once its checks pass")
        return {"merged": False, "reason": "it merges itself once its checks pass", "queued": True}
    commit = (state.get("mergeCommit") or {}).get("oid")
    say("lanes", f"#{n} merged ({plan['method']}) as {str(commit)[:12]}")
    return {"merged": True, "commit": commit}


NO_TRACKS = "the workspace keeps no lanes; it binds no tracks document to sync"


def tracks_now(door: str) -> tuple[int | None, dict]:
    """Go's tracks read (`protocol.TracksRead`) as this machine asks for it, with the status; None
    while it does not answer."""
    try:
        return ask("GET", f"{door}/api/v1/tracks", timeout=30)
    except Unanswered:
        return None, {}


UNREAD = object()  # the lanes before the merge could not be read, so no later sync is known new


def wait_for_lanes(door: str, before, commit: str | None, deadline: float) -> dict:
    """Until Go holds lanes synced at the merge or after it, or refuses the merged document.
    The mirror and the tracks sync move on GitHub's push; nothing here asks them to."""
    while True:
        status, t = tracks_now(door)
        if status is not None and 400 <= status < 500 and status != 429:
            # Waiting does not change what this machine's credential may read.
            why = f"{status} {t.get('code') or t.get('title') or 'refused'}"
            say("lanes", f"the lanes are merged, and the door refused to show this machine the board's lanes ({why})")
            return {"synced": False, "reason": f"the board's lanes could not be read: {why}"}
        if status == 200 and t.get("unbound"):
            say("lanes", NO_TRACKS)
            return {"synced": False, "reason": NO_TRACKS}
        failed = t.get("failed") or {}
        if commit and failed.get("commit") == commit:
            say("lanes", f"the merged document was refused: {failed.get('reason')}")
            return {"synced": False, "reason": f"the merged document was refused: {failed.get('reason')}"}
        synced = (t.get("synced") or {}).get("commit")
        if t.get("lanes") and synced and (synced == commit or before is not UNREAD and synced != before):
            say("lanes", f"the board holds {len(t['lanes'])} lanes, synced at {synced[:12]}")
            return {"synced": True}
        if time.monotonic() + POLL > deadline:
            say("lanes", "the lanes are merged; the board shows them once the platform syncs the repository")
            return {"synced": False}
        sleep(POLL)


def adopt_lanes(root: Path, merge: bool, gh_account: str | None = None) -> int:
    repo = repository(root)
    # A folder's checkout answers for the folder, whose door and GitHub login are the workspace's.
    served = placed_served(root) or root
    bound = checkout_binding.id_at(served)
    door = recorded_door(served, bound) if bound else None
    if door is None:
        raise Stop(f"{root} is not installed yet; run install first")
    name = github_account(served, repo, gh_account)
    try:
        token = ghauth.pinned_token(name)
    except ghauth.TokenUnreadable as e:
        # A pin kept though this session cannot read its token (github_account): the lanes merge as it.
        raise Stop(f"gh could not read the token for {name} in this session ({e.why}), and the lanes merge as that "
                   f"login; run this at the Mac's screen, or {UNLOCK}, then run lanes again") from None
    except ghauth.NoIdentity as e:
        raise Stop(str(e)) from None
    plan = lanes_plan(root, repo, token)
    if not merge:
        say("lanes", f"#{plan['pr']} would merge by {plan['method']} as {name}")
        print(json.dumps(plan))
        return 0
    status, t = tracks_now(door)
    if status == 200 and t.get("unbound"):
        raise Stop(NO_TRACKS)
    before = (t.get("synced") or {}).get("commit") if status == 200 else UNREAD
    out = {"pr": plan["pr"], "url": plan["url"], **merge_lanes(repo, plan, token)}
    if out["merged"]:
        out.update(wait_for_lanes(door, before, out["commit"], time.monotonic() + SYNC_WAIT))
    print(json.dumps(out))
    return 0


def open_desk(root: Path) -> int:
    """The installed workspace's desk, opened where this machine has a browser: its door is the desk's
    own address, `<console>/<team>/<workspace>` (#11915). Not opening is an outcome, said with why."""
    root = placed_served(root) or root
    bound = checkout_binding.id_at(root)
    door = recorded_door(root, bound) if bound else None
    if door is None:
        raise Stop(f"{root} is not installed yet; run /2mw2lt:install")
    why = open_page(door)
    say("desk", f"{door} " + (f"(not opened: {why})" if why else "(opened in your browser)"))
    print(json.dumps({"desk": door, "opened": why is None, **({"why": why} if why else {})}))
    return 0


def end_session(console: str, token: str) -> None:
    """End the console session; one that cannot be ended lapses on its own, and must not hide
    whatever stopped the run."""
    try:
        status, got = call("DELETE", f"{console}/api/install/session", token=token)
    except Stop as e:
        say("session", f"the console session could not be ended ({e}); it lapses on its own")
        return
    if not 200 <= status < 300:
        say("session", f"the console would not end the session ({status}); it lapses on its own")


def uninstall(root: Path, machine: bool = False) -> int:
    # Asked before anything goes. The machine's half needs a release that can take it down, and an
    # agent left serving no workspace follows no release, so a refusal after the checkout's last
    # entry went would name a remedy nothing can take. Every record this run decides on is read
    # whole first, for one that cannot be read says nothing about what it holds.
    if machine and machine_uninstaller(Path.home()) is None:
        say("machine", "nothing was removed from this checkout or this machine")
        return 1
    for record in (root / checkout_binding.BINDING, root / ".env"):
        read_record(record)
    registered()
    moving(root)
    bound = checkout_binding.id_at(root)
    alias = recorded_alias(root)
    try:
        door = recorded_door(root, bound) if bound and alias is None else None
    except Stop as e:
        door = None
        say("credential", f"kept: {e}")
    # A door is this checkout's to revoke and remove only where this machine's own records say so
    # (owned_doors): every registration of this root, under any key, and both sides of an unfinished
    # move. Its `.env` and binding alone prove nothing; a credential at a door they alone name stays.
    owned = owned_doors(root)
    resolved, held = True, []
    for left in owned:
        if (other := held_elsewhere(root, left)) is not None:
            say("credential", f"kept: {left} is {other}'s door, whose credential it is")
        else:
            ended = end_at(left)
            if ended is None:
                # Nothing more goes: this checkout's registrations and binding stay for the run that retries.
                return 1
            resolved = ended[0] and resolved
            if ended[2]:
                # Recorded before its registrations go, and before a later door can stop this run.
                hold_doors(root, [left])
                held.append(left)
        machine_workspaces.remove(machine_workspaces.directory(Path.home()), lambda: registrations(root, left))
    # A door an earlier uninstall left unresolved is read from the record it kept, since that run took
    # the checkout's `.env` and binding: it stays unresolved while its credential stands.
    move = moving(root)
    earlier = [d for d in (move or {}).get("unresolved") or [] if isinstance(d, str)]
    unresolved = []
    for named in dict.fromkeys(d for d in (door, alias, *earlier) if d and d not in owned and held_elsewhere(root, d) is None):
        if present(credential.path_for(named)):
            say("credential", f"kept: {named}, which only this checkout's .env names, is not shown by this "
                              "machine's records to be its door; end this machine's admission there from the desk "
                              "if it holds one, then remove its credential by hand")
            unresolved.append(named)
    resolved = resolved and not unresolved
    if resolved:
        _move_path(root).unlink(missing_ok=True)
    elif unresolved or held:
        # Written before the checkout's door, binding and registrations go, so the next uninstall still
        # finds them: a door whose credential was kept as this checkout's, to be ended again.
        p = _move_path(root)
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        spool.write_atomic(p, json.dumps({"root": str(root.resolve()), "door": "", "priors": held,
                                          "unresolved": unresolved}), mode=0o600)
    _remove_local(root, bound, None)
    if resolved and owned:
        # Only a root this machine's own records registered, and never while a door is unresolved.
        _remove_served_root(root)
    else:
        _say_served_kept(root, "a door this machine was admitted at is unresolved" if not resolved
                         else "no record of this machine's registers it")
    swept = True
    if machine:
        swept = unprovision_machine(Path.home())
    # A revocation that failed, or a credential no record proves this checkout's, leaves the machine
    # admitted on the platform however clean this checkout is, so the exit says it: a scripted
    # decommission learns it was not whole.
    return 0 if resolved and swept else 1


def uninstall_at(root: Path, folder: Path | None, machine: bool) -> int:
    """`uninstall` of whatever stands there: a folder, a checkout some folder or checkout took in, or one of its own."""
    import install_folder
    this = sys.modules[__name__]
    if folder is not None:
        return install_folder.uninstall(this, folder, machine)
    if install_folder.checkout_of(this, root, "uninstall", machine):
        return 0 if not machine or unprovision_machine(Path.home()) else 1
    if held := next((h for _, h in registered() if h.around and machine_workspaces.same(h.root, root)), None):
        return install_folder.install_grow.uninstall_root(this, install_folder, root, held, machine)
    return uninstall(root, machine)


def _remove_local(root: Path, bound: str | None, held: Path | None) -> None:
    """What an install added to this checkout and this machine's agent for `bound`."""
    import hooks
    hooks.uninstall(root)
    say("hooks", "removed")
    env = root / ".env"
    if env.exists():
        ours = {"STEERING_DOOR", "STEERING_AUTHORITY", "STEERING_AGENT_PORT"}
        # In a served root the file and its record stay: the machine's own uninstall judges a kept root by them.
        served = _served_root_shaped(root) is not None
        if not served:
            ours.add("STEERING_AGENT_KEY_FILE")
        lines = env.read_text().splitlines()
        kept = [line for line in lines if assigned(line)[0] not in ours]
        if not served and len(kept) < len(lines) and not any(line.strip() for line in kept) and not env.is_symlink():
            env.unlink()  # it held nothing but ours
        else:
            spool.write_atomic(env, "\n".join(kept) + ("\n" if kept else ""), mode=0o600)
    for leftover in (root / ".claude" / "steering-workspace", root / ".claude" / "steering-launch.py"):
        leftover.unlink(missing_ok=True)
    if bound:
        # The machine's agent stops serving it on its next read of the registry; the job serves
        # the machine's other workspaces and stays. An entry under the binding's name that serves
        # another checkout is that checkout's, the binding here being stale.
        machine_workspaces.remove(machine_workspaces.directory(Path.home()), lambda: [bound] if bound in registrations(root) else [])
        machine_workspaces.poke()
        if held is not None:
            held.unlink(missing_ok=True)
        stopped = _stop_gate_runs(root / ".claude" / "gate-runs")
        if stopped:
            say("agent", f"{stopped} gate run{'s' if stopped != 1 else ''} of this workspace stopped")
        say("agent", f"{bound} deregistered from this machine's agent")
        _remove_checkout_credentials(root)
        try:
            last = not registered()
        except Stop:
            last = False  # a registry that cannot be read is not shown to be empty
        if last:
            say("machine", "this was the last workspace this machine's agent served; the job stays, "
                           "serving nothing and following no release — `install.py uninstall --machine` "
                           "takes it down")


def _served_root_shaped(root: Path) -> Path | None:
    """root resolved, where it stands as a served root does, at ~/served/<owner>/<name>; else None."""
    try:
        real = root.resolve(strict=True)
        served = (Path.home() / "served").resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return real if real.parent.parent == served else None


def _say_served_kept(root: Path, why: str) -> None:
    """Say a served root an uninstall does not judge is kept, and why: its registrations are gone with
    this run, so no later uninstall takes it."""
    if _served_root_shaped(root) is not None:
        say("served", f"kept {root}: {why}; remove it by hand once nothing in it is wanted")


def _remove_served_root(root: Path) -> None:
    """A machine-only install's served root (served_root) is an empty repository install made under
    ~/served/<owner>/<name>, which no session works in: once this machine's records have let it go, it
    goes, and its owner's directory with it when that is left empty. Only one shaped as install makes
    it is taken; one holding anything git or a person put there stays, said with what it holds. A
    removal that fails is said, and costs the uninstall nothing else."""
    if (real := _served_root_shaped(root)) is None:
        return
    if (holds := _served_root_holds(real)) is not None:
        say("served", f"kept {root}: it holds {holds}")
        return
    try:
        shutil.rmtree(real)
    except OSError as e:
        say("served", f"not removed: {root} ({e.strerror or e}); remove it by hand")
        return
    say("served", f"removed {root}, the empty served root install made")
    try:
        real.parent.rmdir()
    except OSError:
        pass  # another repository of the owner's is served here, or the directory holds something else


# What `git init` and install leave in a served root's .git, by name: anything else is someone's. Config
# is held to the keys and values git init and install write; the directories git init makes hold
# nothing but git's own (its sample hooks, which never run, and install's exclude block). A sample hook
# is judged by its name alone, so one a person edited goes with the root: git never runs it.
SERVED_GIT_CONFIG = {
    "core.repositoryformatversion": {"0"}, "core.bare": {"false"}, "core.logallrefupdates": {"true"},
    "core.filemode": {"true", "false"}, "core.ignorecase": {"true", "false"}, "core.precomposeunicode": {"true", "false"},
    "remote.origin.fetch": {"+refs/heads/*:refs/remotes/origin/*"},
}
SERVED_GIT_ANY = {"remote.origin.url", "user.name", "user.email"}


def _served_git(root: Path, *args: str) -> str:
    """git run on the served root alone: none of the caller's repository redirections (GIT_DIR and the
    rest), no walk above it, no prompt and no optional lock. A failure raises OSError naming what git said."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CEILING_DIRECTORIES=str(root.parent), GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, env=env,
                              timeout=PROCESS_LOOKUP_TIMEOUT)
    except subprocess.TimeoutExpired as e:
        raise OSError(f"git {args[0]} gave no answer") from e
    if done.returncode != 0:
        raise OSError((done.stderr or done.stdout).strip() or f"git {args[0]} exited {done.returncode}")
    return done.stdout


def _served_git_holds(root: Path, git: Path) -> str | None:
    """What the root's .git holds beyond git init's and install's, or None. Raises OSError for what
    git or the filesystem cannot read."""
    owner, name = root.parent.name, root.name
    config: dict[str, list[str]] = {}
    for line in _served_git(root, "config", "--local", "--list").splitlines():
        key, _, value = line.partition("=")
        config.setdefault(key, []).append(value)
    # Never printed: an origin someone else set may carry a token in its userinfo.
    if [o.lower() for o in config.get("remote.origin.url", [])] != [f"https://github.com/{owner}/{name}.git".lower()]:
        return "an origin other than install's"
    for key, values in config.items():
        if key in SERVED_GIT_ANY and len(values) == 1:
            continue
        if key not in SERVED_GIT_CONFIG or len(values) != 1 or values[0] not in SERVED_GIT_CONFIG[key]:
            return f"git config {key}"
    counted = dict(line.split(": ", 1) for line in _served_git(root, "count-objects", "-v").splitlines() if ": " in line)
    if counted.get("count") != "0" or counted.get("in-pack") != "0":
        return "objects in git"
    if _served_git(root, "for-each-ref").strip() or _served_git(root, "ls-files", "--stage").strip():
        return "refs or staged files in git"

    def files_under(d: Path) -> list[Path]:
        return [p for p in sorted(d.rglob("*")) if not p.is_dir() or p.is_symlink()]

    for entry in sorted(git.iterdir()):
        n = entry.name
        if entry.is_symlink():
            return f".git/{n}"
        if n == "HEAD":
            if not re.fullmatch(r"ref: refs/heads/[^\s]+\n?", entry.read_text(errors="replace")):
                return ".git/HEAD"
        elif n == "config" or n == "index":
            continue  # its keys judged above; an index with no entry, ls-files said
        elif n == "description":
            if not entry.read_text(errors="replace").startswith("Unnamed repository;"):
                return ".git/description"
        elif n in ("objects", "refs", "branches", "logs"):
            if files_under(entry):
                return f".git/{n}/{files_under(entry)[0].relative_to(entry)}"
        elif n == "hooks":
            if any(not p.name.endswith(".sample") for p in files_under(entry)):
                return "a git hook"
        elif n == "info":
            for p in files_under(entry):
                if p.name != "exclude" or p.parent != entry:
                    return f".git/info/{p.relative_to(entry)}"
                for line in p.read_text(errors="replace").splitlines():
                    line = line.strip()
                    if line and not line.startswith("#") and line.lstrip("/") not in LOCAL_FILES + STEERING_FILES:
                        return ".git/info/exclude"
        else:
            return f".git/{n}"
    return None


def _served_root_holds(root: Path) -> str | None:
    """What a served root holds that install and the agent did not write, or None when it is as install
    made it: its own repository, whose origin in its own config is the address served_root gave it
    for its path, whose .git holds only what git init and install write (_served_git_holds); and
    beside .git only an .env of blank lines and the agent's key-file record, the hooks' settings left
    empty, their lock never written and an empty worktrees directory. Whatever cannot be read holds
    something."""
    git, claude = root / ".git", root / ".claude"
    try:
        if Path(_served_git(root, "rev-parse", "--absolute-git-dir").strip()).resolve() != git:
            return "a repository other than its own"
        if (held := _served_git_holds(root, git)) is not None:
            return held
    except (OSError, UnicodeDecodeError) as e:
        return f"what git could not read: {getattr(e, 'strerror', None) or e}"

    def wrote(path: Path) -> bool:
        if path.is_symlink():
            return False
        if path in (git, claude):
            return path.is_dir()
        if path == root / ".env":
            # What _remove_local leaves: the agent's key-file record, kept there so a root that stays is
            # one 2mw2lt uninstall --machine keeps too (its judge reads that line as not install's).
            return path.is_file() and all(not line.strip() or assigned(line)[0] == "STEERING_AGENT_KEY_FILE"
                                          for line in path.read_text(errors="replace").splitlines())
        if path == claude / "settings.local.json":
            try:
                return path.is_file() and not json.loads(path.read_text() or "{}")
            except (ValueError, UnicodeDecodeError):
                return False
        if path == claude / ".settings.local.json.lock":
            return path.is_file() and path.stat().st_size == 0
        if path == claude / "worktrees":
            return path.is_dir() and not any(path.iterdir())
        return False

    try:
        for path in (*sorted(root.iterdir()), *(sorted(claude.iterdir()) if claude.is_dir() and not claude.is_symlink() else ())):
            if not wrote(path):
                return str(path.relative_to(root))
    except OSError as e:
        return f"what could not be read: {e.strerror or e}"
    return None


# A hang guard for `ps` and `pgrep`, never a speed bound: a lookup that times out is a gate run
# left judging, and a loaded machine stalls one for seconds.
PROCESS_LOOKUP_TIMEOUT = 60


def _gate_run_pids(runs: Path) -> list[tuple[int, str]]:
    """The live gate-run processes a run directory's records name: detached from the agent, they
    outlive the workspace they were commissioned for, delivering to a door that now refuses them.
    A pid whose command no longer names a gate run is not one: the kernel reuses pids."""
    pids: list[tuple[int, str]] = []

    def listed(d: Path) -> list[Path]:
        try:
            return sorted(d.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            return []  # nothing there, or a file, which holds no run
        except OSError as e:
            say("agent", f"{d} could not be listed, so a gate run under it may still be judging: {e.strerror or e}")
            return []

    for record in [run / "run.json" for commission in listed(runs) for run in listed(commission)]:
        try:
            text = record.read_text()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, UnicodeDecodeError) as e:
            say("agent", f"{record} could not be read, so its gate run may still be judging: {e}")
            continue
        try:
            named = json.loads(text).get("pid")
        except (ValueError, AttributeError):
            named = None
        pid = int(named[0]) if isinstance(named, list) and named and isinstance(named[0], (int, float)) else 0
        if pid <= 1:
            say("agent", f"{record} names no process, so its gate run may still be judging")
            continue
        try:
            looked = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True,
                                    text=True, timeout=PROCESS_LOOKUP_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired) as e:
            say("agent", f"gate run {pid} could not be looked up, so it may still be judging: {e}")
            continue
        # A pid that has gone exits 1 and says nothing; any other failure is the lookup's own.
        if looked.returncode != 0 and (looked.returncode != 1 or looked.stderr.strip()):
            say("agent", f"gate run {pid} could not be looked up, so it may still be judging: "
                         f"ps exited {looked.returncode}: {looked.stderr.strip()}")
            continue
        command = looked.stdout
        if "gate-run" in command or "gate_child" in command or "gate-child" in command:
            pids.append((pid, command.strip()))
    return pids


def _stop_gate_runs(runs: Path) -> int:
    """Stop the gate runs parked under `runs`, TERM first — a run parks its judges on it (doc 132
    §4.2) — then KILL what a short wait leaves. How many were stopped."""
    return _terminate([pid for pid, _ in _gate_run_pids(runs)])


def _terminate(pids: list[int]) -> int:
    """Stop `pids`, TERM first — a gate run parks its judges on it (doc 132 §4.2) — then KILL
    what a short wait leaves. How many this user signalled: another user's process is neither
    signalled nor counted, though it may have been waited out."""
    signalled = [pid for pid in pids if _signal(pid, signal.SIGTERM)]
    end = time.monotonic() + 10
    while time.monotonic() < end and any(_alive(pid) for pid in signalled):
        sleep(0.2)
    for pid in signalled:
        if _alive(pid):
            _signal(pid, signal.SIGKILL)
    return len(signalled)


def _signal(pid: int, how: int) -> bool:
    """Signal `pid`, saying whether this user could: a permission failure is not a stop."""
    try:
        os.kill(pid, how)
        return True
    except OSError:
        return False


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True   # another user's process: alive, and not ours to stop


def machine_uninstaller(home: Path) -> Path | None:
    """The active release's own `2mw2lt` when it has `uninstall`; None, said with why, when there is
    none to take this machine's agent down."""
    base = agentjob.root(home)
    current = base / "current"
    try:
        active = current.resolve(strict=True)
    except FileNotFoundError:
        active = None
    except (OSError, RuntimeError) as e:
        say("machine", f"not taken down: {current}, the agent's active release, cannot be read ({e}); fix that, "
                       "then run this again")
        return None
    marker = base / "uninstalled"   # activate.Uninstalled
    kept = None
    if active is None:
        try:
            kept = marker.read_text(errors="replace").splitlines()
        except FileNotFoundError:
            pass
        except OSError as e:
            kept = [f"(the marker cannot be read: {e})"]
    if kept is not None:
        say("machine", f"not taken down: an earlier uninstall already took the agent's release down and kept what "
                       f"{marker} lists, below; no release is left to run it again, so deal with each by hand")
        for line in kept:
            if line.strip():
                say("", line)
        say("machine", f"once each is dealt with, then remove {base}")
        return None
    if active is None or active.parent != (base / "releases").resolve():
        say("machine", f"not taken down: there is no agent release under {base}, so nothing here can take it "
                       "down; let the agent follow the current release first, then run this again")
        return None
    go = go_uninstaller(active)
    if go is None:
        say("machine", f"not taken down: the agent release at {active} does not answer `uninstall` with its own "
                       "usage line; let the agent follow the current release first, then run this again")
    return go


def unprovision_machine(home: Path) -> bool:
    """Take this machine's agent down through the active release's own `2mw2lt uninstall`: the
    closure that runs the agent is the one that takes it down, on launchd and systemd alike. The
    verb refuses by itself while the registry still serves a workspace. Whether it exited 0. The
    release is asked again here: the agent may have followed another since `uninstall` asked."""
    go = machine_uninstaller(home)
    if go is None:
        return False
    say("machine", f"taking this machine's agent down with {go} uninstall")
    try:
        code, _ = _relayed([str(go), "uninstall"], "the agent release's uninstall", relay_errors=True)
    except Stop as e:
        say("machine", f"not taken down: {e}")
        return False
    return code == 0


def _remove_checkout_credentials(root: Path) -> None:
    """The credentials a bound checkout held: the per-session enrollment records every harness
    shares (hooks.tokens_directory), the observe token a local wiring copied in, and the Codex
    forge rule naming this checkout's launcher. A checkout no binding places keeps whatever it
    holds, and the daemon's own workspace keeps its own tokens (hooks.daemon_workspace), as does one
    that cannot be told from it — its forge rule still goes, for the launcher it names goes with
    the uninstall."""
    import codex_rules
    import hooks
    removed: list[str] = []
    daemon = hooks.daemon_workspace(root)
    if daemon is None:
        say("credential", f"kept {root / '.claude' / 'steering-tokens'} and this checkout's hook tokens: whether it is "
                          "the daemon's own workspace, whose tokens are the authority's, cannot be told; remove "
                          "them by hand if it is not")
    elif not daemon:
        tokens = root / ".claude" / "steering-tokens"
        if tokens.is_dir():
            shutil.rmtree(tokens, ignore_errors=True)
            if not tokens.exists():
                removed.append("the sessions' enrollment tokens")
            else:
                say("credential", f"the sessions' enrollment tokens under {tokens} were not all removed; "
                                  "remove them by hand")
        for name in hooks.TOKENS:
            held = root / ".claude" / name
            if held.exists():
                try:
                    held.unlink()
                    removed.append(f"the {name.removeprefix('steering-').replace('-', ' ')}")
                except OSError as e:
                    say("credential", f"{held} was not removed ({e}); remove it by hand")
    if codex_rules.remove(root):
        removed.append("the Codex forge rule")
    if removed:
        say("credential", f"removed from the checkout: {', '.join(removed)}")


def end_at(door: str) -> tuple[bool, list[Path], list[Path], str | None] | None:
    """End this machine's admission at `door` and remove the credential it holds there, as one step
    under the door's lock (credential.end), the file deleted alone having left its binding live and a
    copy of it renewing for a week past expiry (#10135). A file whose revocation fails is kept: deleted,
    it would hide a copy that could still renew. A retired door answers nothing, so nothing is asked of
    it. A placement's enrolment is the agent's, and is left as it is; the install's own exchange beside
    it is not. Whether the platform holds no live admission of this install's after it, the files
    removed, the files kept, and the placement whose enrolment was left; None when the door's lock
    could not be taken, so nothing was done."""
    held = credential.path_for(door)
    asked = not retired(door)
    try:
        ended = credential.end(held, revoke=asked, keep_unrevoked=True)
    except credential.LockRefused as e:
        say("credential", f"{door}: {e}, so its credential was neither revoked nor removed")
        return None
    if ended.held_by is not None:
        say("credential", f"kept: {door} holds the enrolment {ended.held_by}, a placement of this machine, "
                          "which an install never revokes or removes")
    resolved = True
    if not asked and ended.files:
        resolved = False
        say("credential", f"not revoked on coordination: {door} no longer answers, so end this machine's "
                          "admission from the desk")
    for o in ended.files:
        name = f"{door}: {o.path.name}"
        if o.refused is not None:
            resolved = False
            e = o.refused
            status = e.status if isinstance(e, credential.NoCredential) else None
            if status == 404:
                # The route the credential was enrolled at is gone — its workspace moved, its alias was
                # cut, its team renamed — so this machine's own way to end its admission went with it.
                then = ("the door it was enrolled at no longer routes there, the workspace having moved or been "
                        "renamed, so end this machine's admission from the desk if one still stands, then remove "
                        "it by hand")
            elif (isinstance(e, OSError) or (status is None and not e.code)
                  or (status is not None and (status >= 500 or status in (408, 429)))):
                then = "a copy of it held elsewhere could still renew, so the next run asks again"
            else:
                then = ("a copy of it held elsewhere could still renew, and asking again gets the same answer, so "
                        "end this machine's admission from the desk if one still stands, then remove it by hand")
            say("credential", f"{name} kept on this machine, not revoked on coordination: {e}; {then}")
            continue
        if o.revoked:
            say("credential", f"{name}: {o.revoked}")
        if o.removed:
            say("credential", f"{name} removed from this machine")
        else:
            resolved = False
            say("credential", f"{name} kept on this machine: {o.kept}")
    return (resolved, [o.path for o in ended.files if o.removed],
            [o.path for o in ended.files if o.kept is not None], ended.held_by)


def workspace_address(value: str) -> bool:
    """Whether `value` is a workspace's `<team>/<workspace>` address: both slugs in the contract's
    grammar, its team none of the reserved ones a door's address route never carries."""
    team, _, slug = value.partition("/")
    return (re.fullmatch(contract.TEAM_SLUG, team) is not None and team not in contract.RESERVED_TEAM_SLUGS
            and re.fullmatch(contract.WORKSPACE_SLUG, slug) is not None)


def retire_on(console: str, address: str) -> None:
    """Retire the workspace `address` names on coordination, its state kept."""
    # Its own scope: an install's carries the approval page on to GitHub for the repository (#4015).
    token = sign_in(console, f"delete {address}")
    try:
        status, got = call("POST", f"{console}{door_mod.routed(address)}/api/v1/workspace/retirement", {}, token,
                           key=str(uuid.uuid4()))
        if status != 200:
            if got.get("code") == "workspace-retired":
                # A re-run, or another person's delete: the state asked for stands, so this is the
                # outcome the caller wanted, not a refusal.
                say("workspace", f"{address} is retired already; its state is kept on the platform")
                return
            raise Stop(f"coordination would not retire {address} ({status}): {got.get('code') or got}")
        say("workspace", f"{address} retired; its state is kept on the platform")
    finally:
        end_session(console, token)


def delete_workspace(address: str) -> int:
    """Retire the workspace `address` names, for every machine — from anywhere, for one no checkout
    here is bound to as for one that is (#3742). What an install added on a machine is still that
    machine's `uninstall` to remove."""
    retire_on(platform_url(), address)
    return 0


def team_slug(value: str) -> bool:
    """Whether `value` is a team's address, the first segment of its workspaces': never a uuid, which
    the slug grammar would admit and install prints for a workspace."""
    if re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value):
        return False
    return re.fullmatch(contract.TEAM_SLUG, value) is not None and value not in contract.RESERVED_TEAM_SLUGS


def delete_team(slug: str) -> int:
    """Name where the team addressed `slug` is retired, and retire nothing. Retiring a team erases
    its records, so it is its owner's act in the desk (team-retire-erases-design.md, item 5). Nothing
    is signed in for or asked of the platform: the desk has no address of a team's own, so its root
    and the menu path are named."""
    raise Stop(f"install retires no team: only {slug}'s owner retires it, in the desk. On {platform_url()}, "
               "choose Team settings in the account menu, then Retire")


def create_at(address: str) -> int:
    """Create the workspace `address` names — the repository `<team>/<workspace>` in the team
    slugged `<team>` — on the platform, joining no machine. A plain `install` in its repository
    does the same creation and then admits the machine it runs on."""
    console = platform_url()
    token = sign_in(console, f"create {address}")
    try:
        access = go_access(console, token)
        slug = address.split("/")[0]
        team = next((t for t in access["teams"] if isinstance(t, dict) and t.get("slug") == slug), None)
        if team is None:
            slugs = sorted(t["slug"] for t in access["teams"] if isinstance(t, dict) and t.get("slug"))
            raise Stop(f"you are in no team addressed {slug}"
                       + (f"; your teams' addresses begin {', '.join(slugs)}" if slugs else ""))
        if team.get("owner") is not True:
            raise Stop(f"only a team's owner creates its workspaces; you are a member of {slug}")
        got = create_workspace(console, token, team["id"], address)
        print(json.dumps({"workspace": got.get("address") or address}))
        return 0
    finally:
        end_session(console, token)


def main(argv: list[str]) -> int:
    if verb_help.help_requested("install", argv):
        print(verb_help.script_help("install", topic=argv[0] if len(argv) == 2 else None)); return 0
    args = list(argv)
    if args[:1] == ["retire"]:
        return verb_help.error("install", "`retire` is gone: `install.py delete <team>/<workspace>` "
                                          "retires the workspace for every machine")
    action = args[0] if args[:1] in (["uninstall"], ["lanes"], ["desk"], ["create"], ["delete"]) else "install"
    if action != "install":
        args.pop(0)
    merge = False
    codex = False
    machine = False
    move_root = False
    tracks = False
    team = None
    gh_account = None
    invite = None
    login = None
    machine_only = None
    clone = None
    door = None
    named: dict[str, list[str]] = {}  # what only a folder of repositories takes, by its flag
    paths: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("--workspace", "--retire-workspace"):
            # Both read as "this machine's part of the workspace" while retiring the workspace for
            # every machine — a leave ask that ended the workspace. Uninstall leaves; delete retires.
            return verb_help.error("install", "uninstall removes this machine from the workspace; "
                                              "`install.py delete <team>/<workspace>` retires the "
                                              "workspace for every machine")
        if arg == "--machine":
            if action != "uninstall":
                return verb_help.error("install", "--machine is only for uninstall")
            machine = True; i += 1; continue
        if arg == "--merge":
            if action != "lanes":
                return verb_help.error("install", "--merge is only for lanes")
            merge = True; i += 1; continue
        if arg == "--codex":
            if action != "install":
                return verb_help.error("install", "--codex is only for install")
            codex = True; i += 1; continue
        if arg == "--tracks":
            if action != "install":
                return verb_help.error("install", "--tracks is only for install")
            tracks = True; i += 1; continue
        if arg == "--move-root":
            if action != "install":
                return verb_help.error("install", "--move-root is only for install")
            if move_root:
                return verb_help.error("install", "move-root may appear once")
            move_root = True; i += 1; continue
        if arg == "--team":
            if action != "install":
                return verb_help.error("install", "--team is only for install")
            if i + 1 >= len(args) or args[i + 1].startswith("-") or not args[i + 1].strip() or len(args[i + 1].split()) > 1:
                return verb_help.error("install", "missing team value")
            if team is not None:
                return verb_help.error("install", "team may appear once")
            team = args[i + 1]; i += 2; continue
        if arg == "--gh-account":
            if action not in ("install", "lanes"):
                return verb_help.error("install", "--gh-account is only for install and lanes")
            if i + 1 >= len(args) or args[i + 1].startswith("-"):
                return verb_help.error("install", "missing gh-account value")
            if gh_account is not None:
                return verb_help.error("install", "gh-account may appear once")
            gh_account = args[i + 1]; i += 2; continue
        if arg == "--login":
            if action != "install":
                return verb_help.error("install", "--login is only for install")
            if i + 1 >= len(args) or not LOGIN.fullmatch(args[i + 1].removeprefix("@")):
                return verb_help.error("install", "--login takes a GitHub login")
            if login is not None:
                return verb_help.error("install", "login may appear once")
            login = args[i + 1].removeprefix("@"); i += 2; continue
        if arg == "--door":
            if action != "install":
                return verb_help.error("install", "--door is only for install")
            if i + 1 >= len(args) or args[i + 1].startswith("-") or not args[i + 1].strip():
                return verb_help.error("install", "missing door value")
            if door is not None:
                return verb_help.error("install", "door may appear once")
            door = args[i + 1]; i += 2; continue
        if arg == "--machine-only":
            if action != "install":
                return verb_help.error("install", "--machine-only is only for install")
            if i + 1 >= len(args) or not REPO.fullmatch(args[i + 1]):
                return verb_help.error("install", "--machine-only takes the repository as owner/name")
            if machine_only is not None:
                return verb_help.error("install", "machine-only may appear once")
            machine_only = args[i + 1]; i += 2; continue
        if arg == "--clone":
            if action != "install":
                return verb_help.error("install", "--clone is only for install")
            if i + 1 >= len(args) or not REPO.fullmatch(args[i + 1]):
                return verb_help.error("install", "--clone takes the repository as owner/name")
            if clone is not None:
                return verb_help.error("install", "clone may appear once")
            clone = args[i + 1]; i += 2; continue
        if arg in ("--with", "--skip", "--name", "--charter"):
            if action != "install":
                return verb_help.error("install", f"{arg} is only for install")
            value = args[i + 1] if i + 1 < len(args) else ""
            if not (REPO.fullmatch(value) if arg != "--name" else value.strip() and not value.startswith("-")):
                return verb_help.error("install", f"{arg} takes " + ("the workspace's name" if arg == "--name" else "a repository as owner/name"))
            if arg in named and arg in ("--name", "--charter"):
                return verb_help.error("install", f"{arg[2:]} may appear once")
            named.setdefault(arg, []).append(value); i += 2; continue
        if arg.startswith("-"):
            return verb_help.error("install", f"unknown option {arg!r}")
        # An invitation code is taken as one wherever it stands, so `/2mw2lt:install <code>` runs as typed.
        if INVITE.fullmatch(arg) and action == "install":
            if invite is not None:
                return verb_help.error("install", "invite code may appear once")
            invite = arg; i += 1; continue
        paths.append(arg); i += 1
    if action != "install" and (codex or team is not None
                                or (action != "lanes" and gh_account is not None)):
        return verb_help.error("install", f"{action} does not accept install options")
    if len(paths) > 1:
        return verb_help.error("install", "too many workspace paths")
    if action == "create" and (len(paths) != 1 or not workspace_address(paths[0])):
        return verb_help.error("install", "create takes one explicit `<team>/<workspace>` address")
    if action == "delete" and (len(paths) != 1 or not (workspace_address(paths[0]) or team_slug(paths[0]))):
        return verb_help.error("install", "delete takes one explicit `<team>/<workspace>` address, or a "
                                          "`<team>` to be told where its owner retires it — never `.`, a workspace id, "
                                          "or the checkout's binding")
    if machine_only is not None:
        # Each its own refusal: a served root is made, not a checkout named, and no gh login is read.
        if paths or clone is not None:
            return verb_help.error("install", "--machine-only makes its own served root and takes no workspace path")
        if gh_account is not None:
            return verb_help.error("install", "--machine-only reads no GitHub login, so it takes no --gh-account")
        if tracks:
            return verb_help.error("install", "--machine-only drafts no lanes: they are the repository's, "
                                              "from a checkout of it")
    if door is not None:
        # Judged before any sign-in or request; the console is the door's own unless one is named.
        door = held_door(door)
        if not os.environ.get("STEERING_PLATFORM", "").split():
            os.environ["STEERING_PLATFORM"] = door_mod.split(door)[0]
    if clone is not None:
        target = Path(paths[0]) if paths else Path.cwd() / clone.split("/")[1]
        paths = [str(clone_checkout(clone, target.absolute()))]
    root = None
    folder = None
    import install_folder
    this = sys.modules[__name__]
    if action not in ("create", "delete") and machine_only is None:
        anchor = Path(paths[0]) if paths else Path.cwd()
        try:
            folder = folder_root(anchor, timeout=LOCAL_READ_SECONDS)
            root = folder or common_root(anchor, timeout=LOCAL_READ_SECONDS)
            dirs = [root, root] if folder else local_read(["git", "-C", str(anchor), "rev-parse", "--path-format=absolute",
                               "--git-dir", "--git-common-dir"], f"the git directories of {anchor}",
                              capture_output=True, text=True, check=True).stdout.splitlines()
        except LocalReadTimeout as why:
            # A busy machine is not a directory that is no checkout: say which read waited, and stop.
            raise Stop(f"{why}; run {action} again") from None
        except UntrustedFolder as why:
            raise Stop(str(why)) from None
        except Exception as why:
            # No lookup finds a folder no install has made a workspace of, or one an uninstall left half done.
            if (not anchor.is_dir() or "not a git repository" not in str(getattr(why, "stderr", ""))
                    or action != "install" and not (action == "uninstall" and install_folder.installed(this, anchor.resolve()))):
                raise Stop("this is not a Git checkout; run it from the repository to install") from None
            root = folder = anchor.resolve()
            dirs = [root, root]
        if action != "desk" and Path(dirs[0]).resolve() != Path(dirs[1]).resolve():
            # What either writes is the shared checkout's, so one worktree's uninstall took every
            # sibling's hooks and door (#3431). The desk only reads the shared checkout's door.
            raise Stop(f"{anchor} is a linked worktree; {action} acts on the checkout its worktrees "
                       f"share, so run it from {root}")
    global _at, _at_line
    _at = ""
    _at_line = time.monotonic()
    if folder is not None:
        if action == "lanes":
            raise Stop(f"{folder} is a folder of repositories: run lanes on the checkout its lanes are read from")
        if codex:
            raise Stop("a folder's brain is Claude's, the one kept to its repositories alone, so it is not installed with --codex; "
                       "install one repository with it, from inside it")
    elif named:
        raise Stop(f"{', '.join(named)}: only for a folder of repositories" + (f", and {root} is one repository's checkout" if root else ""))
    try:
        if action == "create":
            return create_at(paths[0])
        if action == "delete":
            return delete_workspace(paths[0]) if workspace_address(paths[0]) else delete_team(paths[0])
        if action == "lanes":
            return adopt_lanes(root, merge, gh_account)
        if action == "desk":
            return open_desk(root)
        if action == "uninstall":
            with wiring():
                return uninstall_at(root, folder, machine)
        if folder is not None:
            return install_folder.install(
                this, folder, install_folder.Asked(team, gh_account, invite, login, move_root, door, tracks,
                                                   *(named.get(f, [None])[0] for f in ("--name", "--charter")),
                                                   *(tuple(named.get(f, ())) for f in ("--with", "--skip"))))
        if root is not None and paths:
            install_folder.refuse_inside(this, root, Path(paths[0]))
        return install(root, team, gh_account, invite, login, machine_only, move_root, door, tracks, **({"cloned": True} if clone else {}))
    except KeyboardInterrupt:
        raise Stop(f"stopped at {_at or action}; run {action} again to resume") from None
    except LocalReadTimeout as e:
        raise Stop(f"stopped at {_at or action}: {e}; run {action} again") from None
    except UntrustedFolder as e:
        raise Stop(str(e)) from None
    except subprocess.TimeoutExpired as e:
        raise Stop(f"stopped at {_at or action}: {Path(str(e.cmd[0])).name} did not answer in "
                   f"{e.timeout:g}s; run {action} again") from None
    except OSError as e:
        where = f" ({e.filename})" if e.filename else ""
        raise Stop(f"stopped at {_at or action}: {e.strerror or e}{where}; "
                   f"fix that, then run {action} again") from None


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
