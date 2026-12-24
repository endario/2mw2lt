"""GitHub identities for workspace launches and standalone legacy callers."""
from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
import json
from dataclasses import dataclass
from pathlib import Path

import machine_workspaces


class NoIdentity(RuntimeError):
    """The pinned account named no token, so nothing may run as it."""


class NoLogin(NoIdentity):
    """gh is signed in to no account at all."""


class TokenUnreadable(NoIdentity):
    """A login gh lists as signed in, whose token could not be read in this session. `why` is what
    gh said. A Mac's login keychain is closed to a session away from its screen, and gh reports the
    token of a login that is signed in and working as absent (#14437): so this is no verdict on the
    login, and a caller with another login it can read passes this one over and names it, rather
    than stopping at it. A gh that was not asked to the end is not this: it says nothing about the
    login, and may pass, so it stays a NoIdentity a caller stops on."""

    def __init__(self, name: str, why: str, message: str | None = None):
        super().__init__(message or f"no token for account {name!r}: {why}")
        self.name, self.why = name, why


# git asks `gh` for a GitHub credential, which answers with `GH_TOKEN` when one is set.
GIT_HELPER = "!gh auth git-credential"


def only_helper(scope: str = "", helper: str = GIT_HELPER) -> list[tuple[str, str]]:
    """git config entries making `helper` the one helper git asks, for `scope` (a URL, or every
    host): the empty value first resets every helper configured before it, the machine's included."""
    key = f"credential.{scope}.helper" if scope else "credential.helper"
    return [(key, ""), (key, helper)]


def account() -> str:
    """The legacy standalone process pin, or an empty string when it pins none."""
    return os.environ.get("STEERING_GH_ACCOUNT", "").strip()


def pinned_token(name: str, run=subprocess.run) -> str:
    """The named account's token, or a refusal.

    `gh` ignores an empty `GH_TOKEN` and uses whichever account is active, so a pin that
    resolves to nothing is worse than no pin: it looks configured and is not.
    """
    try:
        r = run(["gh", "auth", "token", "-h", "github.com", "-u", name],
                capture_output=True, text=True, timeout=30)
    except (subprocess.TimeoutExpired, OSError) as e:
        # Not TokenUnreadable: gh was not asked to the end, which is no verdict on the token and
        # may pass, so a caller stops here rather than passes the login over.
        raise NoIdentity(f"gh auth token for {name!r}: {type(e).__name__}") from e
    token = r.stdout.strip()
    if r.returncode != 0 or not token:
        said = r.stderr.strip() or "gh printed nothing"
        raise TokenUnreadable(name, _line(said), f"no token for account {name!r}: {said}")
    return token


def pin_into(env: dict, root: Path | None = None) -> str | None:
    """Apply this workspace's identity; a registered pin that cannot resolve is refused.

    Standalone legacy launches retain their warning-and-fallback behavior (doc 08).
    """
    entry = machine_workspaces.at(root) if root is not None else None
    if entry is not None:
        for key in ("GH_TOKEN", "GITHUB_TOKEN", "STEERING_GH_ACCOUNT"):
            env.pop(key, None)
        name = entry.gh_account or ""
    else:
        name = account()
    if not name:
        return None
    try:
        env["GH_TOKEN"] = pinned_token(name)
    except NoIdentity as e:
        if entry is not None:
            raise NoIdentity(f"workspace {entry.root} cannot run as GitHub account {name!r}: {e}") from e
        why = f"gh identity {name!r} unresolved, this session runs as the active account: {e}"
        print(why, file=sys.stderr, flush=True)
        return why
    return None


def readable_accounts(repo: str) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """Signed-in GitHub logins whose own token can read `repo`, without switching gh's login; the
    logins GitHub refused it to, each with what gh said; and the logins whose own token could not be
    read in this session, each with what gh said. GitHub answers 404 for a repository a login cannot
    see, and 401 or 403 to a login it refuses (an organization's SAML or OAuth app policy); any
    other failure, a rate limit's 403 included, is not an answer about the login, so it is raised
    naming the login and what gh said. A token that cannot be read is no answer about its login
    either (`TokenUnreadable`, #14437), so its login is passed over and named rather than stopped at:
    the caller goes on with the logins it can read, and stops only when it can read none, or when gh
    was not asked to the end, which says nothing about the login and may pass (#14443)."""
    with _asking_gh():
        tokens, unreadable, _ = _tokens()
        readable, refused = [], {}
        for name, token in tokens.items():
            result = subprocess.run(["gh", "api", "--hostname", "github.com", f"repos/{repo}"], capture_output=True, text=True,
                                    timeout=30, env={**os.environ, "GH_TOKEN": token})
            status = re.search(r"\(HTTP (\d{3})\)", result.stderr)
            if result.returncode == 0:
                readable.append(name)
            elif status and status[1] in ("401", "403") and "rate limit" not in result.stderr.lower():
                refused[name] = _said(result)
            elif not (status and status[1] == "404"):
                raise NoIdentity(f"gh could not check whether {name} reads {repo} ({_said(result)}); "
                                 f"run `gh api --hostname github.com repos/{repo}` as {name} to see why, "
                                 "then run install again")
        return readable, refused, unreadable


@dataclass(frozen=True)
class Repository:
    """What GitHub says of a repository to one login. `slug` is its name now, whatever name it was asked by."""
    id: int
    slug: str
    owner_id: int
    organization: bool
    fork: bool
    archived: bool
    writes: bool


# What GitHub says to one login of each repository asked for, by the name asked in lower case: None for one it
# shows that login nothing of, and its own words for one it refuses.
Facts = dict[str, "Repository | str | None"]
_ASKED_AT_ONCE = 50
_FACTS = ("databaseId nameWithOwner isFork isArchived viewerPermission "
          "owner{__typename ...on User{databaseId} ...on Organization{databaseId}}")


def repositories(slugs: list[str]) -> tuple[dict[str, Facts], dict[str, str], str | None]:
    """What GitHub says of `slugs` to each signed-in login; the logins passed over, each with why: a token this
    session cannot read, or one GitHub no longer takes; and gh's active login. Any other failure is raised, as in
    `readable_accounts`."""
    with _asking_gh():
        tokens, passed, active = _tokens()
        said: dict[str, Facts] = {}
        for name, token in tokens.items():
            facts: Facts = {}
            for at in range(0, len(slugs), _ASKED_AT_ONCE):
                batch = [slug.split("/", 1) for slug in slugs[at:at + _ASKED_AT_ONCE]]
                query = " ".join(f"r{i}:repository(owner:{json.dumps(o)},name:{json.dumps(n)}){{{_FACTS}}}"
                                 for i, (o, n) in enumerate(batch))
                done = subprocess.run(["gh", "api", "--hostname", "github.com", "graphql", "-f", f"query={{{query}}}"],
                                      capture_output=True, text=True, timeout=60, env={**os.environ, "GH_TOKEN": token})
                # gh exits 1 for an answer that lacks any one of them, and prints it all the same.
                got = json.loads(done.stdout) if done.stdout.strip().startswith("{") else {}
                if got.get("message") == "Bad credentials":
                    passed[name] = "GitHub no longer takes its token"
                    break
                if not isinstance(got.get("data"), dict):
                    raise NoIdentity(f"gh could not read these repositories as {name} ({_said(done)}); run install again")
                why: dict[str, list[dict]] = {}
                for e in got.get("errors") or []:
                    why.setdefault((e.get("path") or [""])[0], []).append(e)
                for i, (o, n) in enumerate(batch):
                    # An error that names no place may be of any of them.
                    row, errors = got["data"].get(f"r{i}"), [*why.get(f"r{i}", []), *why.get("", [])]
                    types = {e.get("type") for e in errors}
                    if row is not None and not errors:
                        fact = Repository(row["databaseId"], row["nameWithOwner"], row["owner"]["databaseId"],
                                          row["owner"]["__typename"] == "Organization", row["isFork"], row["isArchived"],
                                          row["viewerPermission"] in ("ADMIN", "MAINTAIN", "WRITE"))
                    elif row is None and types == {"NOT_FOUND"}:
                        fact = None
                    elif "FORBIDDEN" in types <= {"NOT_FOUND", "FORBIDDEN"}:  # the whole of it, or a part it answers without
                        fact = str(next(e.get("message") for e in errors if e.get("type") == "FORBIDDEN"))
                    else:
                        raise NoIdentity(f"gh could not read {o}/{n} as {name} "
                                         f"({next((e['message'] for e in errors if e.get('message')), None) or _said(done)}); run install again")
                    facts[f"{o}/{n}".lower()] = fact
            else:
                said[name] = facts
        return said, passed, active


def _tokens() -> tuple[dict[str, str], dict[str, str], str | None]:
    """Each signed-in login's own token; the logins whose token this session cannot read, with what gh said; and
    the login gh has active."""
    got = subprocess.run(["gh", "auth", "status", "--hostname", "github.com", "--json", "hosts"],
                         capture_output=True, text=True, timeout=30,
                         env={k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")})
    if got.returncode:
        if "unknown flag: --json" in got.stderr:
            raise NoIdentity("this GitHub CLI lacks `gh auth status --json hosts`. Upgrade gh, then run install again")
        raise NoIdentity(f"gh could not list its accounts ({_said(got)}); run `gh auth status`")
    rows = [row for row in json.loads(got.stdout)["hosts"].get("github.com", []) if row.get("login")]
    if not rows:
        raise NoLogin("gh is signed in to no GitHub account; run `gh auth login`, then run install again")
    tokens, unreadable = {}, {}
    for name in dict.fromkeys(row["login"] for row in rows):
        try:
            tokens[name] = pinned_token(name)
        except TokenUnreadable as e:
            unreadable[name] = e.why
        except NoIdentity as e:
            # gh was not asked to the end (TokenUnreadable says why that is no verdict on the
            # login): a stop, so that a stall cannot have another login pinned for it. The
            # command named is the one pinned_token runs, host included.
            raise NoIdentity(f"{e}; run `gh auth token -h github.com -u {name}` to see why, "
                             "then run install again") from None
    return tokens, unreadable, next((row["login"] for row in rows if row.get("active")), None)


@contextlib.contextmanager
def _asking_gh():
    """gh missing, silent or answering what is not its own shape, as a `NoIdentity` that says which."""
    try:
        yield
    except FileNotFoundError:
        raise NoIdentity("install the GitHub CLI (gh), then run install again") from None
    except subprocess.TimeoutExpired as e:
        raise NoIdentity(f"gh did not answer within {e.timeout:.0f}s ({' '.join(e.cmd[:3])}); "
                         "check the network, then run install again") from None
    except (OSError, ValueError, KeyError) as e:
        raise NoIdentity(f"GitHub accounts could not be checked ({type(e).__name__}: {e}); run `gh auth status`") from None


def _said(done: subprocess.CompletedProcess) -> str:
    """gh's own last line of complaint, or its exit status when it printed none."""
    return _line(done.stderr or "") or f"exit {done.returncode}"


def _line(said: str) -> str:
    """The last line of what gh said, so a multi-line complaint is one line to name a login with."""
    lines = said.strip().splitlines()
    return lines[-1] if lines else ""
