#!/usr/bin/env python3
"""Join this Mac to the fleet, or hand it back, in one command (doc 209 §4.1, §4.9).

    sudo python3 fleet_mac.py join <owner>/<name>     as an admin, on the Mac
    sudo python3 fleet_mac.py hand-back
    python3 fleet_mac.py --host <ssh target> join <owner>/<name>
                                                      from another machine: the same, run there over ssh

Joining makes the hidden service user _2mw2lt, installs its toolchain, the plugin and the machine's
agent as that user, the boot job, and the CI kit, dormant until CI is turned on at the console. It stops only for what is the person's: the device-code
approval and a Claude account. Handing back lets the platform retire the machine's sessions and
revoke its admission, disposes of every kept image, and removes the boot job and the user with its
home. Nothing either does reaches into the home of the login that ran it.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "steering"))
from atomic_file import write_atomic
import door_opener
from service_account import RECORDS, USERS, Refused, create, login_disabled, native, one, prove_home_boundary, read_user

ACCOUNT = "_2mw2lt"
HOME = USERS / ACCOUNT
BOOT = ROOT / "skills/install/mac-agent-boot.sh"
BOOT_LABEL = "com.2mw2lt.agent-boot." + ACCOUNT
BOOT_JOB = Path("/Library/LaunchDaemons") / (BOOT_LABEL + ".plist")
# Written by root once the platform has let this machine go, read by a rerun that finds the agent gone. It
# lives outside the service home, in a root-owned directory, since the service user owns its home and the
# agent runs as it: nothing the service user can write may say the platform let go.
TAKEN_BACK = Path("/var/db") / ("com.2mw2lt.hand-back." + ACCOUNT)
RUNTIME = ROOT / "steering/host/runtime-tools.sh"
# The temporary directories every login writes, where a session and a gate run leave scratch by name.
RUNS, SHARED = Path("/private/tmp"), Path("/private/var/tmp")
MARKETPLACE, PLUGIN = "endario/2mw2lt", "2mw2lt@2mw2lt"
PYTHON = "3.13"
# A hang guard for each fetch-and-install step, never a speed bound. The machine's install is not
# bounded here: it waits on a person's approval and bounds its own children.
FETCH = 1800
STAGE = 300
# ci-setup's own run deadline (10 minutes, cisetup.Main) leaves its Lima download unbounded, which it says
# takes most of an hour on a slow link: two hours ends only a hang.
CI_SETUP = 7200
# The floor rate --host's staging is bounded at, below the tens of KB/s ci-setup's download allows for, so
# the carried Lima tarball's 50 MB is given the time a slow link takes.
STAGE_RATE = 16 << 10
# What --host carries to the Mac: this script and everything it reads.
PAYLOAD = ("steering/host/darwin/fleet_mac.py", "steering/host/darwin/service_account.py", "steering/atomic_file.py",
           "steering/door_opener.py", "version.txt", "steering/host/runtime-tools.sh", "skills/install/mac-agent-boot.sh")
# A repository as GitHub names one, as install.py's machine-only install takes it.
REPO = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}/[A-Za-z0-9._-]{1,100}")
PROXY_ENV = ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy")

# The CI kit `2mw2lt ci-setup` lays (machine/internal/ci/cisetup), root's throughout, so root may run its
# binary. Root never runs one the service user could have written: the kit's own, or the release's from a
# package whose digest the platform's door states, each staged in a root-owned 0700 directory first.
# Spelled in parts: the public plugin's guard refuses a home-directory path written whole.
KIT = Path("/Users") / "Shared" / "2mw2lt-ci"
KIT_JOB = Path("/Library/LaunchDaemons/com.2mw2lt.ci-host.plist")
KIT_USER = "_2mw2lt_cihost"
KIT_HOME = Path("/Users") / KIT_USER
KIT_OWNER = 0
STAGES = Path("/var/db")
BINARY_LIMIT = 200 << 20
# ci-setup's exit for a --plan that refuses (cisetup.PlanRefused): a binary that predates --plan refuses
# the flag with 1, so it is told apart.
PLAN_REFUSED = 3
# A hang guard for the kit's removal, whose own deadline is 5 minutes (cisetup removeMain).
REMOVE = 900
# The Lima ci-setup pins (a guard holds these to cisetup.go's): --host carries it from the machine running
# this, since root on the Mac has no proxy and the download has timed out on a slow link.
LIMA_URL = "https://github.com/lima-vm/lima/releases/download/v2.3.0/lima-2.3.0-Darwin-arm64.tar.gz"
LIMA_SHA256 = "b7af444bd8f91d3c307477e562f2cf3bd7595d62b9429185e4fa841563578cfc"
LIMA_STAGED = "lima.tar.gz"
# The console whose door the machine's install below admits it at, as install.py names it with no
# STEERING_PLATFORM, which as_service does not pass: a workspace's door is <console>/<team>/<workspace>.
PLATFORM = "https://console.2mw2lt.com"
CREDENTIAL_HEADER = "X-Steering-Agent-Credential"
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
# A header value with nothing a client refuses: visible ASCII, no space or line break.
TOKEN = re.compile(r"[!-~]{1,8192}")
VERSION = re.compile(r"[0-9A-Za-z.+-]{1,64}")
SLUG = re.compile(r"/[A-Za-z0-9][A-Za-z0-9._-]{0,99}/[A-Za-z0-9][A-Za-z0-9._-]{0,99}")


# The pacing wait's own seam: a test replaces this, never the shared time module's.
sleep = time.sleep


def say(step, text):
    print(f"fleet-mac: {step}: {text}", flush=True)


def refuse_host():
    if sys.platform != "darwin":
        raise Refused("only a Mac joins the fleet this way")
    if os.geteuid() != 0:
        raise Refused("it runs as root: run it with sudo, as an admin of this Mac")


def admin_login():
    """The admin who ran sudo: the login whose home the service user must be shut out of."""
    name = os.environ.get("SUDO_USER", "")
    if not name or name == "root":
        raise Refused("it names the login that runs it by sudo's SUDO_USER, and there is none: run it with sudo from that login")
    login = read_user(name)
    if login is None:
        raise Refused(f"the login {name} that runs it does not read from the directory")
    return login


def group_id():
    group = native(["/usr/bin/dscl", "-plist", ".", "-read", "/Groups/" + ACCOUNT, "PrimaryGroupID"], missing=True)
    return None if group is None else int(one(plistlib.loads(group), "PrimaryGroupID"))


def service_refusal(account):
    """Why the account under ACCOUNT is not one this script makes, or None."""
    groups = set(map(int, native(["/usr/bin/id", "-G", ACCOUNT]).split()))
    for wrong, why in ((account["uid"] >= 500, f"its id {account['uid']} is not below 500"),
                       (group_id() != account["gid"], "its primary group is not its own"),
                       (0 in groups or 80 in groups, "it is in wheel or admin"),
                       (account["home"] != HOME, f"its home is {account['home']}"),
                       (account["shell"] != "/usr/bin/false", f"its shell is {account['shell']}"),
                       (not login_disabled(ACCOUNT), "its login is not disabled")):
        if wrong:
            return why
    return None


def foreign(why):
    return Refused(f"{ACCOUNT} exists and is not the account this makes ({why}); inspect it with dscl before running this again")


def unfinished_group(record):
    """The group id of a record an interrupted create left before its home, or None for anything else."""
    gid = group_id()
    if (record["shell"] not in ([], ["/usr/bin/false"]) or not login_disabled(ACCOUNT)
            or gid is None or gid >= 500 or HOME.exists()):
        return None
    return gid


def service_account():
    """The service user, made when absent, finished when a run stopped partway, refused when foreign."""
    record = read_user(ACCOUNT, authority=True)
    if record is None:
        if HOME.exists() or HOME.is_symlink():
            raise Refused(f"{HOME} exists without the {ACCOUNT} account; move it aside, then run this again")
        say("account", f"making {ACCOUNT}: hidden, login disabled, its own group, a private home")
        return create(ACCOUNT, system=True)
    if record.get("unfinished"):
        gid = unfinished_group(record)
        if gid is None:
            raise foreign("a user record without a home that this did not leave")
        say("account", f"finishing {ACCOUNT}, which a run stopped partway through")
        return create(ACCOUNT, {"gid": gid}, system=True)
    why = service_refusal(record)
    if why:
        raise foreign(why)
    say("account", f"{ACCOUNT} stands")
    return record


def shut_out(account, admin):
    """Prove the service user cannot enter the admin's home, adding nothing to it (doc 209 §4.1)."""
    try:
        prove_home_boundary(account, admin)
    except Refused:
        raise Refused(f"{ACCOUNT} can reach into {admin['home']}, the home of the login that ran this. Closing it is an ACL on "
                      "that home, which only that login's person decides; with their word, run "
                      f"sudo chmod +a 'user:{ACCOUNT} deny list,search' {admin['home']}, then run this again") from None
    say("boundary", f"{ACCOUNT} is refused entry to {admin['home']}, which nothing here changed")


def as_service(account, argv, step, *, stdin=None, timeout=None):
    """Run argv as the service user with its own home, its output passed through as it comes; a step
    given a timeout is ended past it."""
    home = str(account["home"])
    env = {"HOME": home, "USER": ACCOUNT, "LOGNAME": ACCOUNT, "SHELL": "/bin/bash",
           "PATH": f"{home}/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"}
    for name in ("LANG", "TERM") + PROXY_ENV:
        if name in os.environ:
            env[name] = os.environ[name]
    try:
        result = subprocess.run(argv, user=account["uid"], group=account["gid"], extra_groups=[], env=env,
                                cwd=home, input=stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Refused(f"{step} had not finished after {timeout} s and was ended; running this again resumes") from None
    if result.returncode:
        raise Refused(f"{step} failed (exit {result.returncode}); what it said is above, and running this again resumes")


def plugin_root(account):
    """Where the service user's Claude home installed the plugin, or None."""
    try:
        entries = json.loads((account["home"] / ".claude/plugins/installed_plugins.json").read_text())["plugins"][PLUGIN]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    for entry in entries if isinstance(entries, list) else []:
        path = Path(entry.get("installPath") or "/") if isinstance(entry, dict) else Path("/")
        if path.is_relative_to(account["home"]) and (path / "steering/enroll/install.py").is_file():
            return path
    return None


def toolchain(account):
    """uv and Python, the Claude CLI and the plugin, each into the service home and each kept when present."""
    bin_dir = account["home"] / ".local/bin"
    # The service user cannot read this script's copy, which sits in the caller's home or a 0700 stage:
    # the installer is handed to its shell on stdin.
    uv = RUNTIME.read_bytes() + b'\nTMP=$(mktemp -d); trap \'rm -rf "$TMP"\' EXIT; install_uv "$HOME/.local/bin"\n'
    as_service(account, ["/bin/bash", "-s"], "installing uv", stdin=uv, timeout=FETCH)
    as_service(account, [str(bin_dir / "uv"), "python", "install", PYTHON, "--default"], f"installing Python {PYTHON}",
               timeout=FETCH)
    if not (bin_dir / "claude").exists():
        as_service(account, ["/bin/bash", "-c", "curl -fsSL https://claude.ai/install.sh | bash"], "installing the Claude CLI",
                   timeout=FETCH)
    say("toolchain", f"uv, Python {PYTHON} and the Claude CLI stand in {bin_dir}")
    if plugin_root(account) is None:
        claude = str(bin_dir / "claude")
        try:
            listed = "2mw2lt" in json.loads((account["home"] / ".claude/plugins/known_marketplaces.json").read_text())
        except (OSError, ValueError, TypeError):
            listed = False
        if not listed:
            as_service(account, [claude, "plugin", "marketplace", "add", MARKETPLACE], "adding the 2mw2lt marketplace",
                       timeout=FETCH)
        as_service(account, [claude, "plugin", "install", PLUGIN, "--scope", "user"], "installing the 2mw2lt plugin",
                   timeout=FETCH)
    root = plugin_root(account)
    if root is None:
        raise Refused(f"the 2mw2lt plugin installed, and {ACCOUNT}'s Claude home does not record where; inspect "
                      f"{account['home']}/.claude/plugins/installed_plugins.json")
    say("plugin", f"2mw2lt stands at {root}")
    return root


def join(repo, lima=None):
    refuse_host()
    if not REPO.fullmatch(repo):
        raise Refused(f"{repo} is not a repository as GitHub names one, owner/name")
    admin = admin_login()
    account = service_account()
    shut_out(account, admin)
    root = toolchain(account)
    # A hand-back that stopped partway leaves its record, which a join that stops before here must keep: the
    # install below admits the machine anew, and only then is the record stale.
    forget_taken_back()
    say("agent", "installing this machine's agent as the service user; give the page and code it prints to "
                 "the team's owner, who approves it at their own desk")
    as_service(account, [str(account["home"] / ".local/bin/python3"), str(root / "steering/enroll/install.py"),
                         "--machine-only", repo], "the machine's install")
    if subprocess.run(["/bin/bash", str(BOOT), ACCOUNT]).returncode:
        raise Refused("writing the boot job failed; what it said is above, and running this again resumes")
    say("joined", f"this Mac serves {repo} as {ACCOUNT}. What is still the person's: a Claude account, as a "
                f"0600 file {account['home']}/.config/claude-token-<name>.env owned by {ACCOUNT}, holding "
                "CLAUDE_CODE_OAUTH_TOKEN, CLAUDE_ACCOUNT_UUID and CLAUDE_ORGANIZATION_UUID")
    # Said for the service user, which has no screen of its own (doc 209 §4.2), and a grant belongs to one
    # login (doc 141 §3): the step the launcher's notice names is not this Mac's to take, and only a Privacy
    # Preferences profile from an MDM grants it (doc 179 §3). In plain words: a tenant cannot read these.
    say("privacy", f"{ACCOUNT} has no screen of its own, so nobody answers a macOS privacy prompt it raises. On a Mac an "
                   "MDM manages, a Privacy Preferences profile for \"2mw2lt agent\" (com.2mw2lt.agent) is the grant; without "
                   "one, work that touches a folder macOS guards stops there.")
    # The agent is up before the kit adds its user to the socket group, since the kit's release is read on the
    # credential its admission writes; it rejoins the group by its own one restart on kit-access-denied.
    try:
        lay_kit(account, lima)
    except KitUnsupported as error:
        raise Refused(f"this Mac has joined the fleet and serves {repo}, and this run lays no CI kit: {error}") from None
    except (Refused, OSError, ValueError) as error:
        raise Refused(f"this Mac has joined the fleet and serves {repo}, and laying its CI kit failed, which running this again "
                      f"retries: {error}") from None
    return 0


def platform():
    """This Mac's platform as a release names its packages."""
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(os.uname().machine, os.uname().machine)
    return f"darwin-{arch}"


def agent_binary(account):
    """The service user's active agent release's `2mw2lt`, as build-machine.sh places it, or None."""
    path = account["home"] / ".local/share/2mw2lt-agent/current/bin" / platform() / "2mw2lt"
    return path if path.is_file() else None

# --- The CI kit ------------------------------------------------------------------------------------

class KitUnsupported(Refused):
    """A Mac no run lays the kit on."""


@contextlib.contextmanager
def kit_stage():
    """A directory root alone can enter, for the binary root runs; gone when the block ends."""
    stage = Path(tempfile.mkdtemp(prefix="com.2mw2lt.ci-kit.", dir=str(STAGES)))
    try:
        st = os.lstat(stage)
        if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise Refused(f"the staging directory {stage} is not root's at mode 0700")
        yield stage
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def kit_file(name, limit):
    """The bytes of the kit's bin/<name>, or None when it is absent. Read only when the file and each kit
    directory above it are root's and writable by no one else, never through a link, and through the
    descriptor it was judged on, so nothing can swap it between the check and the read."""
    for directory in (KIT, KIT / "bin"):
        try:
            st = os.lstat(directory)
        except FileNotFoundError:
            return None
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != KIT_OWNER or st.st_mode & 0o022:
            raise Refused(f"{directory} is not a directory root alone can write (owner {st.st_uid}, mode "
                          f"{stat.filemode(st.st_mode)}), so nothing in it is run as root; inspect it")
    return root_bytes(KIT / "bin" / name, limit)


def root_bytes(path, limit):
    """The bytes of a file root alone can write, read through the descriptor it was judged on, or None
    when it is absent."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise Refused(f"{path} does not open as a file ({error.strerror}), so it is not run as root; inspect it") from None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != KIT_OWNER or st.st_mode & 0o022:
            raise Refused(f"{path} is not a file root alone can write (owner {st.st_uid}, mode "
                          f"{stat.filemode(st.st_mode)}), so it is not run as root; inspect it")
        data = f.read(limit + 1)
    if len(data) > limit:
        raise Refused(f"{path} is over {limit} bytes, which no kit file is")
    return data


def staged(stage, binary, version):
    """The release layout ci-setup reads, laid in the stage: <release>/bin/<platform>/2mw2lt, and the
    version beside the release, which setup writes to the kit's bin/version."""
    release = stage / "release"
    where = release / "bin" / platform()
    where.mkdir(parents=True, mode=0o700)
    write_new(release / "version.txt", (version + "\n").encode(), 0o644)
    write_new(where / "2mw2lt", binary, 0o755)
    return where / "2mw2lt"


def write_new(path, data, mode):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(path, mode)


def kit_release(stage):
    """The kit's own binary staged, with its version, or None when it has none; a kit that stands with no
    version is laid again from the release, since setup would otherwise remove the kit's bin/version."""
    binary = kit_file("2mw2lt", BINARY_LIMIT)
    if binary is None:
        return None
    version = (kit_file("version", 256) or b"").decode("utf-8", "replace").strip()
    if not VERSION.fullmatch(version):
        say("ci kit", f"the kit's binary stands with no version in {KIT}/bin/version; it is laid again from the release")
        return None
    return staged(stage, binary, version), binary, version


def door_open(url, token, headers=None):
    """A GET to the platform's door on the machine's credential, on the one client every door request
    goes out on; an HTTPError for any answer but 200."""
    request = urllib.request.Request(url, headers={CREDENTIAL_HEADER: token, "User-Agent": door_opener.client("fleet-mac"),
                                                   **(headers or {})})
    return door_opener.OPENER.open(request, timeout=STAGE)


def transport(error):
    """A transport failure named without its message, which can quote a request header the credential is in."""
    if isinstance(error, http.client.IncompleteRead):
        return f"IncompleteRead, {len(error.partial)} bytes of its last read arrived"
    if isinstance(error, urllib.error.URLError) and isinstance(error.reason, OSError):
        error = error.reason
    if isinstance(error, OSError) and error.strerror:
        return f"{type(error).__name__}: {error.strerror}"
    return type(error).__name__


def platform_door(door):
    """door without a trailing slash when it is a workspace's door on the platform's own origin, else None:
    the address is read from a file the service user writes, and only the platform may state the digest."""
    if not isinstance(door, str):
        return None
    door = door.rstrip("/")
    try:
        parts, home = urllib.parse.urlsplit(door), urllib.parse.urlsplit(PLATFORM)
    except ValueError:
        return None
    if (parts.scheme, parts.netloc.lower()) != (home.scheme, home.netloc) or parts.query or parts.fragment \
            or not SLUG.fullmatch(parts.path) or "/." in parts.path:
        return None
    return door


def machine_credentials(account):
    """The machine's live credentials for a workspace door on the platform, read as data from the service
    user's enrolment files: each is only ever presented to the platform's own origin, which refuses one
    that was altered."""
    folder = account["home"] / ".config/2mw2lt/credentials"
    try:
        names = sorted(os.listdir(folder))
    except FileNotFoundError:
        names = None
    except OSError as error:
        raise Refused(f"{folder} does not open ({transport(error)}), so the release the kit is laid from cannot be read") from None
    held, passed = [], []
    for name in names or []:
        if not name.endswith(".json"):
            continue
        try:
            # Non-blocking, so a named pipe planted here is refused by the fstat rather than holding root.
            fd = os.open(folder / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError as error:
            passed.append(f"{name} does not open as a file ({transport(error)})")
            continue
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode):
                passed.append(f"{name} is not a regular file")
                continue
            if st.st_uid != account["uid"]:
                passed.append(f"{name} is not {ACCOUNT}'s own file")
                continue
            if st.st_size > 65536:
                passed.append(f"{name} is {st.st_size} bytes, more than a credential file holds")
                continue
            try:
                held_file = json.loads(f.read())
            except ValueError:
                passed.append(f"{name} is not JSON")
                continue
        why = ("is not a JSON object" if not isinstance(held_file, dict)
               else "is not marked native" if not held_file.get("native")
               else "holds no credential string" if not isinstance(held_file.get("credential"), str) else None)
        if why:
            passed.append(f"{name} {why}")
            continue
        if not TOKEN.fullmatch(held_file["credential"]):
            # Never echoed: a header the client refuses quotes it whole.
            passed.append(f"{name} holds a credential of no token's shape")
            continue
        door = platform_door(held_file.get("door"))
        if door is None:
            passed.append(f"{name} is for a door off {PLATFORM}")
            continue
        exp = held_file.get("exp")
        if type(exp) is not int:
            passed.append(f"{name} states no expiry")
            continue
        if exp <= time.time():
            passed.append(f"{name}'s credential expired at {exp}")
            continue
        held.append((door, held_file["credential"]))
    if not held:
        why = "; ".join(passed) or (f"there is no {folder}" if names is None else f"{folder} holds no .json file")
        raise Refused(f"{ACCOUNT} holds no live machine credential for a workspace door on {PLATFORM} ({why}), so the "
                      "release the kit is laid from cannot be read; once the agent has renewed it, run this again")
    return held


def door_target(account):
    """The door, the machine's credential and the release it states for this platform: sha, digest, bytes."""
    answers = []
    for door, token in machine_credentials(account):
        try:
            with paced_open(f"{door}/steering/agent/target", token, f"the release target at {door}") as answer:
                said = json.loads(answer.read(65536))
        except Refused as error:
            answers.append(str(error))
            continue
        except urllib.error.HTTPError as error:
            answers.append(f"{door} answered {error.code}{refusal_of(error)}")
            continue
        except ValueError:
            answers.append(f"{door} answered no JSON")
            continue
        except (OSError, http.client.HTTPException) as error:
            answers.append(f"{door} did not answer whole ({transport(error)})")
            continue
        platforms = said.get("platforms") if isinstance(said, dict) else None
        own = platforms.get(platform()) if isinstance(platforms, dict) else None
        why = ("states no release sha" if not isinstance(said, dict) or not isinstance(said.get("sha"), str) or not SHA.fullmatch(said["sha"])
               else f"states no package for {platform()}" if not isinstance(own, dict)
               else f"states {platform()}'s digest in no sha256 form" if not isinstance(own.get("digest"), str) or not DIGEST.fullmatch(own["digest"])
               else f"states {platform()}'s package size outside 1 to {BINARY_LIMIT} bytes"
               if type(own.get("bytes")) is not int or not 0 < own["bytes"] <= BINARY_LIMIT else None)
        if why:
            answers.append(f"{door} {why}")
            continue
        return door, token, said["sha"], own["digest"], own["bytes"]
    raise Refused("the platform's door stated no agent release to lay the kit from: " + "; ".join(answers))


PROBLEM_CODE = re.compile(r"[a-z][a-z0-9-]{1,63}")


def refusal_of(error):
    """What the door's problem body says of an HTTPError, its code and title, read bounded and closed; empty
    where it says nothing this can name. The body is the door's, never the credential."""
    try:
        body = json.loads(error.read(4096) or b"null")
    except (OSError, ValueError, http.client.HTTPException):
        body = None
    finally:
        error.close()
    if not isinstance(body, dict) or not isinstance(body.get("code"), str) or not PROBLEM_CODE.fullmatch(body["code"]):
        return ""
    title = body.get("title") if isinstance(body.get("title"), str) else ""
    title = "".join(c for c in title if c.isprintable())[:160]
    return f" ({body['code']}{': ' + title if title else ''})"


def paced_open(url, token, what, headers=None):
    """door_open with the door's pacing, a 503 with Retry-After in whole seconds, waited out as progress for up
    to FETCH s: its in-flight limit and its package queue answer so. Any other answer is its HTTPError."""
    deadline = time.monotonic() + FETCH
    while True:
        try:
            return door_open(url, token, headers)
        except urllib.error.HTTPError as error:
            if error.code != 503:
                raise
            after = (error.headers.get("Retry-After") or "").strip() if error.headers else ""
            error.close()
            if not after:
                raise Refused(f"the door answered 503 for {what} with no Retry-After") from None
            if not re.fullmatch(r"[0-9]{1,6}", after):
                raise Refused(f"the door answered 503 for {what} with a Retry-After of {after[:32]!r}, not whole seconds") from None
            if int(after) == 0:
                raise Refused(f"the door answered 503 for {what} with a Retry-After of 0 s") from None
            if time.monotonic() + int(after) >= deadline:
                raise Refused(f"the door paced {what} {after} s past the {FETCH} s this waits") from None
            say("ci kit", f"the door is pacing {what}; asking again in {after} s")
            sleep(int(after))


def fetch_package(door, token, sha, size, into):
    """The stated package of this platform, streamed by root into the stage and hashed as it lands. The
    door's pacing is its queue, waited out here and said as progress."""
    what = f"{platform()}'s package of {sha[:12]}"
    try:
        answer = paced_open(f"{door}/steering/agent/package/{sha}/{platform()}", token, what,
                            {"X-Steering-Agent-Package-Pacing": "retry"})
    except urllib.error.HTTPError as error:
        raise Refused(f"the door answered {error.code} for {what}{refusal_of(error)}") from None
    except (OSError, http.client.HTTPException) as error:
        raise Refused(f"the door did not serve {what} ({transport(error)})") from None
    digest, landed = hashlib.sha256(), 0
    fd = os.open(into, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with answer, os.fdopen(fd, "wb") as out:
            while landed <= size and (chunk := answer.read(1 << 16)):
                landed += len(chunk)
                digest.update(chunk)
                out.write(chunk)
    except (OSError, http.client.HTTPException) as error:
        raise Refused(f"{platform()}'s package of {sha[:12]} broke off with {landed} of {size} bytes written ({transport(error)})") from None
    return landed, "sha256:" + digest.hexdigest()


def package_members(package, sha):
    """The binary, the version and the revision of a verified package, read by their exact names and
    nothing extracted: an archive holding a link, or a path that is absolute or climbs out, is refused whole."""
    wanted = {f"bin/{platform()}/2mw2lt": BINARY_LIMIT, "version.txt": 256, "REVISION": 256}
    found = {}
    try:
        with tarfile.open(package, "r:gz") as archive:
            for member in archive:
                name = member.name
                if name.startswith("/") or ".." in name.split("/"):
                    raise Refused(f"the package of {sha[:12]} holds {name!r}, a path outside it; nothing of it is unpacked")
                if member.issym() or member.islnk():
                    raise Refused(f"the package of {sha[:12]} holds {name!r}, a link; nothing of it is unpacked")
                if name in wanted:
                    if not member.isreg() or name in found or member.size > wanted[name]:
                        raise Refused(f"the package of {sha[:12]} holds {name} other than as one file of at most "
                                      f"{wanted[name]} bytes; nothing of it is unpacked")
                    found[name] = archive.extractfile(member).read()
    except (tarfile.TarError, EOFError, OSError) as error:
        raise Refused(f"the package of {sha[:12]} does not read as a tar archive ({error})") from None
    missing = [name for name in wanted if name not in found]
    if missing:
        raise Refused(f"the package of {sha[:12]} holds no {', '.join(missing)}")
    revision = found["REVISION"].decode("utf-8", "replace").strip()
    if revision != sha:
        raise Refused(f"the package of {sha[:12]} names its revision {revision[:40] or 'nothing'}")
    version = found["version.txt"].decode("utf-8", "replace").strip()
    if not VERSION.fullmatch(version):
        raise Refused(f"the package of {sha[:12]} names no version in its version.txt")
    return found[f"bin/{platform()}/2mw2lt"], version


def door_release(stage, account):
    """The release's binary staged from the package the platform's door states, with its version. The
    package is fetched by root into the stage, so nothing the service user writes is between its hash and
    its unpacking; its digest and the version come from the door, never from a file the service user writes."""
    door, token, sha, digest, size = door_target(account)
    say("ci kit", f"fetching {platform()}'s package of release {sha[:12]} from the platform's door")
    package = stage / "package.tar.gz"
    landed, got = fetch_package(door, token, sha, size, package)
    if landed != size:
        raise Refused(f"{platform()}'s package of {sha[:12]} came to {landed} bytes, not the {size} the door stated; "
                      "nothing of it was run")
    if got != digest:
        raise Refused(f"{platform()}'s package of {sha[:12]} hashes to {got}, not the {digest} the door stated; "
                      "nothing of it was run")
    binary, version = package_members(package, sha)
    package.unlink()
    return staged(stage, binary, version), binary, version


def setup_env():
    """The environment root runs a staged ci-setup in; HTTPS_PROXY passes through for its Lima download."""
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": "/var/root"}
    env.update({name: os.environ[name] for name in PROXY_ENV if name in os.environ})
    return env


def ci_setup(binary, args, step):
    """The staged binary's ci-setup, as root."""
    try:
        result = subprocess.run([str(binary), "ci-setup", *args], env=setup_env(), cwd=str(binary.parent), timeout=CI_SETUP)
    except subprocess.TimeoutExpired:
        raise Refused(f"{step} had not finished after {CI_SETUP} s and was ended; running this again resumes") from None
    if result.returncode:
        raise Refused(f"{step} failed (exit {result.returncode}); what ci-setup said is above, and running this again resumes")


def lay_kit(account, lima=None):
    """Lay the CI kit for the service user's agent, dormant until CI is turned on at the console: with the
    kit's own binary on a rejoin, else with the release's from the door."""
    if platform() != "darwin-arm64":
        raise KitUnsupported(f"the CI kit runs Lima's arm64 build, and this Mac's architecture is {os.uname().machine}")
    with kit_stage() as stage:
        found = kit_release(stage)
        if found is not None:
            say("ci kit", f"laying the CI kit again with its own binary, release {found[2]}")
        else:
            found = door_release(stage, account)
        binary, data, version = found
        # ci-setup runs beside its binary, so a tarball named from where this was run is named whole.
        ci_setup(binary, [ACCOUNT] + (["--lima-tarball", os.path.abspath(lima)] if lima else []), "laying the CI kit")
    laid = kit_file("2mw2lt", BINARY_LIMIT)
    if laid is None or hashlib.sha256(laid).digest() != hashlib.sha256(data).digest():
        raise Refused(f"ci-setup ended and {KIT}/bin/2mw2lt is not the binary it was run as; inspect it")
    said = (kit_file("version", 256) or b"").decode("utf-8", "replace").strip()
    if said != version:
        raise Refused(f"ci-setup ended and {KIT}/bin/version reads {said[:64]!r}, not the release's {version}; inspect it")
    say("ci kit", f"the CI kit stands at {KIT}, release {version}, until CI is turned on at the console")


# --- The kit's removal (documentation/ci/runner-one-click/hand-back.md §4) ---------------------------

def remover_dir():
    """Where the current release's remover is kept, root's alone, from before the platform is asked until
    the kit's removal succeeds: a rerun after the take-back has no credential left to fetch it with."""
    return STAGES / "com.2mw2lt.ci-remove"


def kit_stands():
    """Whether any part of the kit stands: a removal stopped partway removes its job and directories before
    its service user, so the user's record or home is the kit too."""
    return (os.path.lexists(KIT_JOB) or os.path.lexists(KIT) or os.path.lexists(KIT_HOME)
            or read_user(KIT_USER) is not None)


def staged_remover():
    """The kept remover's path, or None when none is kept; checked as root_bytes checks a kit file, in a
    directory root alone can enter."""
    where = remover_dir()
    try:
        st = os.lstat(where)
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != KIT_OWNER or stat.S_IMODE(st.st_mode) != 0o700:
        raise Refused(f"remover-stage-unsafe: {where} is not a directory root alone can enter (owner {st.st_uid}, mode "
                      f"{stat.filemode(st.st_mode)}), so nothing in it is run as root; inspect it")
    return None if root_bytes(where / "2mw2lt", BINARY_LIMIT) is None else where / "2mw2lt"


def stage_remover(account):
    """Keep the current release's remover before the platform is asked, while the machine's credential
    stands: fetched from the package the platform's door states, never the kit's own binary, which is the
    release that laid it and may predate the removal's checks. Nothing is fetched with no kit standing, and
    a remover kept by an earlier run is checked and used again."""
    if not kit_stands():
        return None
    found = staged_remover()
    if found is not None:
        plan_removal(found)
        return found
    # Planned in the fetch's own stage, so a binary that predates the checks is never kept for a rerun.
    with kit_stage() as stage:
        fetched, binary, version = door_release(stage, account)
        plan_removal(fetched)
    where = remover_dir()
    where.mkdir(mode=0o700, exist_ok=True)
    os.chmod(where, 0o700)
    part = where / "2mw2lt.part"
    part.unlink(missing_ok=True)
    write_new(part, binary, 0o755)
    os.replace(part, where / "2mw2lt")
    held = os.open(where, os.O_RDONLY)
    try:
        os.fsync(held)
    finally:
        os.close(held)
    say("ci kit", f"kept release {version}'s remover in {where} for the kit's removal")
    return staged_remover()


def plan_removal(binary):
    """The remover's plan, said; one that does not know --plan predates the removal's checks and is refused."""
    try:
        result = subprocess.run([str(binary), "ci-setup", "--remove", "--plan", ACCOUNT], env=setup_env(),
                                cwd=str(binary.parent), capture_output=True, text=True, timeout=STAGE)
    except subprocess.TimeoutExpired:
        raise Refused(f"remover-plan-unanswered: the remover's plan had not answered after {STAGE} s") from None
    if result.returncode == PLAN_REFUSED:
        raise Refused(f"remover-plan-refused: the remover refused to plan the kit's removal: {result.stderr.strip()}")
    if result.returncode == 1:
        raise Refused("remover-predates-checks: the release's ci-setup refused --remove --plan (exit 1), "
                      "so it predates the checks the kit's removal needs and is not run")
    if result.returncode:
        raise Refused(f"remover-plan-failed: the remover's plan ended with exit {result.returncode}: "
                      f"{result.stderr.strip()[:400] or 'it said nothing'}")
    for line in result.stdout.splitlines():
        say("ci kit", line.removeprefix("ci-setup --remove --plan: "))


def remove_kit():
    """Run the kept remover for the leaving login once the user is gone, and answer what it said; the
    remover goes only once it succeeds, so a refused or partial removal is run again by a rerun."""
    if not kit_stands():
        shutil.rmtree(remover_dir(), ignore_errors=True)
        return None
    binary = staged_remover()
    if binary is None:
        raise Refused(f"remover-unstaged: the CI kit at {KIT} stands and no verified remover is kept for it, and with the "
                      f"machine handed back none can be fetched; remove it by hand with sudo 2mw2lt ci-setup --remove {ACCOUNT}, "
                      "from a current agent release")
    try:
        result = subprocess.run([str(binary), "ci-setup", "--remove", ACCOUNT], env=setup_env(), cwd=str(binary.parent),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=REMOVE)
    except subprocess.TimeoutExpired:
        raise Refused(f"remover-unfinished: the kit's removal had not finished after {REMOVE} s and was ended; "
                      "running this again resumes it") from None
    said = [line for line in result.stdout.splitlines() if line.strip()]
    for line in said:
        say("ci kit", line)
    if result.returncode:
        refusals = [line for line in said if line.startswith("ci-setup --remove refused:")]
        why = (refusals or said or ["it said nothing"])[-1]
        raise Refused(f"remover-refused: the kit's removal refused (exit {result.returncode}): {why}; "
                      "running this again runs it again")
    shutil.rmtree(remover_dir())
    return said[-1].removeprefix("ci-setup --remove: ").rstrip(".") if said else "the CI kit's removal said nothing"


def kept_images(account, agent):
    """Dispose of each image the agent lists as kept; a refusal is said, and the image goes with the home."""
    try:
        listed = subprocess.run([str(agent), "sandbox", "list"], user=account["uid"], group=account["gid"], extra_groups=[],
                                env={"HOME": str(account["home"]), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
                                cwd=str(account["home"]), capture_output=True, text=True, timeout=STAGE)
    except subprocess.TimeoutExpired:
        listed = subprocess.CompletedProcess([], 1, stdout="", stderr=f"no answer within {STAGE} s")
    if listed.returncode:
        say("images", f"the kept images could not all be listed ({listed.stderr.strip() or listed.returncode}); "
                      "each goes with the home")
    for line in listed.stdout.splitlines():
        launch = line.split("\t", 1)[0].strip()
        if not launch:
            continue
        try:
            as_service(account, [str(agent), "sandbox", "dispose", launch], f"disposing of launch {launch}'s image",
                       timeout=STAGE)
        except Refused as error:
            say("images", f"{error}; it goes with the home")


def taken_back(uid):
    """Whether this machine's take-back already finished for the account of this uid: the platform answered
    left for every workspace, and a run recorded it before it ended anything."""
    try:
        return json.loads(TAKEN_BACK.read_text()).get("uid") == uid
    except (OSError, ValueError, AttributeError):
        return False


def record_taken_back(uid):
    """Record, before anything is ended, that the platform has let this machine go."""
    write_atomic(TAKEN_BACK, json.dumps({"uid": uid, "at": int(time.time())}), mode=0o600)


def forget_taken_back():
    TAKEN_BACK.unlink(missing_ok=True)


def end_admission(account):
    """With no agent release, a join that stopped partway: the install admits the machine before it
    installs the agent, and makes each served root before it signs in. A served root is ended by the
    install's own uninstall, which revokes its credential at the door or refuses."""
    served = sorted(p for p in (account["home"] / "served").glob("*/*") if p.is_dir() and not p.is_symlink())
    if not served:
        return "and it was never admitted"
    root, python = plugin_root(account), account["home"] / ".local/bin/python3"
    if root is None or not python.exists():
        raise Refused(f"{served[0]} stands, so this machine may be admitted, and neither an agent nor the plugin is "
                      "left to end that; remove the machine from the desk, then move that served root aside and run this again")
    for each in served:
        say("platform", f"ending the admission {each} was made for")
        as_service(account, [str(python), str(root / "steering/enroll/install.py"), "uninstall", str(each)],
                   f"ending {each}'s admission", timeout=FETCH)
    return "and its admission is revoked"


def loaded(label):
    return subprocess.run(["/bin/launchctl", "print", label], capture_output=True).returncode == 0


def owned_processes(uid):
    rows = native(["/bin/ps", "-axo", "pid=,uid="]).decode().splitlines()
    return [int(pid) for pid, owner in (row.split() for row in rows if row.strip()) if int(owner) == uid]


def end_processes(uid):
    """Stop the service user's launchd domain, then every process it still runs, TERM first. The domain is
    the agent's own and launchd respawns its helpers (distnoted, cfprefsd, trustd) for as long as it stands,
    so the kill alone never ends them; booting it out ends the agent's job with them."""
    if loaded(f"user/{uid}"):
        native(["/bin/launchctl", "bootout", f"user/{uid}"])
    for how in (signal.SIGTERM, signal.SIGKILL):
        for pid in owned_processes(uid):
            try:
                os.kill(pid, how)
            except ProcessLookupError:
                pass
        deadline = time.monotonic() + 10
        while owned_processes(uid) and time.monotonic() < deadline:
            time.sleep(0.2)
    left = owned_processes(uid)
    if left:
        raise Refused(f"{ACCOUNT}'s processes {', '.join(map(str, left))} outlived KILL; run this again once they end")


def detach_images(home):
    """Detach every disk image attached from inside the home, so removing it frees what they hold."""
    for image in plistlib.loads(native(["/usr/bin/hdiutil", "info", "-plist"])).get("images", []):
        devices = [e["dev-entry"] for e in image.get("system-entities", []) if "dev-entry" in e]
        if not str(image.get("image-path", "")).startswith(str(home) + "/") or not devices:
            continue
        # The whole disk is the shortest entry, and detaching it takes its slices. Its user's processes
        # have ended, so what still holds it is Spotlight's indexer, which force passes (doc 209 §4.7).
        disk = min(devices, key=len)
        if subprocess.run(["/usr/bin/hdiutil", "detach", disk], capture_output=True).returncode:
            native(["/usr/bin/hdiutil", "detach", "-force", disk])
        say("images", f"detached {image['image-path']}")


def remove_owned(path, uid):
    if path.is_symlink() or not path.exists():
        return
    if path.stat().st_uid != uid:
        raise Refused(f"{path} is not {ACCOUNT}'s, so it is not removed; inspect it, then run this again")
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def own_temp(account):
    """The temporary directory macOS gives the service user, which its agent's TMPDIR names; None when it
    cannot be told, which is said."""
    try:
        said = subprocess.run(["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"], user=account["uid"], group=account["gid"],
                              extra_groups=[], env={}, cwd="/", capture_output=True, text=True, timeout=30)
        where = Path(said.stdout.strip())
        if said.returncode == 0 and where.is_absolute() and where != Path("/"):
            return where
        why = said.stderr.strip() or f"exit {said.returncode}"
    except (OSError, subprocess.SubprocessError) as error:
        why = str(error)
    say("scratch", f"{ACCOUNT}'s own temporary directory cannot be told ({why}), so what its agent left there stays")
    return None


def scratch(uid, own):
    """What the service user's sessions and its agent's gate runs and launches left outside its home, as the
    machine's own uninstall lists it (machine/internal/uninstall/places.go tempLeftovers)."""
    found = [RUNS / f"claude-{uid}", RUNS / f"cc-socks-{uid}", RUNS / f"2mw2lt-{uid}",
             SHARED / f"2mw2lt-gates-{uid}", SHARED / f"2mw2lt-gate-records-{uid}"]
    named = [(RUNS, "2mw2lt-run-*")]
    if own is not None:
        found.append(own / f"2mw2lt-gate-records-{uid}")
        named.append((own, "2mw2lt-pane-*.lock"))
    for where, pattern in named:
        for path in sorted(where.glob(pattern)):
            with contextlib.suppress(FileNotFoundError):
                if path.lstat().st_uid == uid:  # another login's runs leave the same names
                    found.append(path)
    return found


def remove_boot_job():
    if loaded("system/" + BOOT_LABEL):
        native(["/bin/launchctl", "bootout", "system/" + BOOT_LABEL])
    if BOOT_JOB.exists():
        BOOT_JOB.unlink()
        say("boot", f"removed {BOOT_JOB}")


def hand_back():
    refuse_host()
    record = read_user(ACCOUNT, authority=True)
    if record is None:
        remove_boot_job()
        forget_taken_back()
        if HOME.exists() or HOME.is_symlink():
            raise Refused(f"{HOME} exists without the {ACCOUNT} account, so this did not make it; inspect it")
        kit = remove_kit()
        say("handed back", f"{ACCOUNT} is not on this Mac, and {kit}" if kit else f"{ACCOUNT} is not on this Mac")
        return 0
    outcome = "and it was never admitted"
    if record.get("unfinished"):
        if unfinished_group(record) is None:
            raise foreign("a user record without a home that this did not leave")
    else:
        why = service_refusal(record)
        if why:
            raise foreign(why)
        agent = agent_binary(record)
        if taken_back(record["uid"]):
            # An earlier run saw the platform let go and then ended the agent, which the take-back needs
            # alive: asking again would refuse for good. The images go with the home.
            say("platform", "the platform has already let this machine go; not asking again")
            outcome = "and its admission is revoked"
        elif agent is not None:
            # The platform retires the machine's sessions and revokes its admission once none runs;
            # until it has, nothing below is touched. The kit's remover is kept first, while the
            # machine's credential can still fetch it.
            stage_remover(record)
            say("platform", "asking the platform to take this machine back")
            as_service(record, [str(agent), "hand-back"], "the platform's take-back")
            record_taken_back(record["uid"])
            kept_images(record, agent)
            outcome = "and its admission is revoked"
        else:
            outcome = end_admission(record)
        # Nothing may start the agent again once the domain is booted out.
        remove_boot_job()
        end_processes(record["uid"])
        detach_images(record["home"])
        remove_owned(HOME, record["uid"])
        for left in scratch(record["uid"], own_temp(record)):
            remove_owned(left, record["uid"])
    remove_boot_job()
    native(["/usr/bin/dscl", ".", "-delete", f"{RECORDS}/{ACCOUNT}"])
    if group_id() is not None:
        native(["/usr/bin/dscl", ".", "-delete", "/Groups/" + ACCOUNT])
    forget_taken_back()
    kit = remove_kit()
    say("handed back", f"{ACCOUNT}, its home and its boot job are gone, {outcome}" + (f"; {kit}" if kit else ""))
    return 0


def carried_lima(given=None):
    """The pinned Lima tarball for --host to carry, checked against the pin here as ci-setup checks it on the
    Mac; None, said, when it cannot be fetched here, and the Mac's ci-setup fetches it itself."""
    if given:
        data = Path(given).read_bytes()
    else:
        try:
            with urllib.request.urlopen(LIMA_URL, timeout=STAGE) as answer:
                data = answer.read(BINARY_LIMIT + 1)
                length = (answer.headers.get("Content-Length") or "").strip()
        except (OSError, ValueError, http.client.HTTPException) as error:
            say("lima", f"{LIMA_URL} could not be fetched here ({transport(error)}); the Mac's ci-setup fetches it itself")
            return None
        # A fixed-length answer cut short ends a bounded read early rather than raising.
        if length.isascii() and length.isdigit() and len(data) < int(length):
            say("lima", f"{LIMA_URL} was cut short here at {len(data)} of {length} bytes; the Mac's ci-setup fetches it itself")
            return None
    got = hashlib.sha256(data).hexdigest()
    if got != LIMA_SHA256:
        raise Refused(f"the Lima tarball from {given or LIMA_URL} hashes to sha256 {got}, not the pin {LIMA_SHA256}")
    return data


def remote(host, args, lima=None):
    """Carry PAYLOAD, and Lima when given, to host over ssh and run this there with sudo; the stage goes
    when it ends."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name in PAYLOAD:
            archive.add(str(ROOT / name), arcname=name)
        if lima is not None:
            entry = tarfile.TarInfo(LIMA_STAGED)
            entry.size, entry.mode = len(lima), 0o600
            archive.addfile(entry, io.BytesIO(lima))
    bound = STAGE + len(buffer.getvalue()) // STAGE_RATE
    try:
        staged = subprocess.run(["ssh", host, 'umask 077 && d=$(mktemp -d "${TMPDIR:-/tmp}/2mw2lt-fleet-mac.XXXXXX") '
                                 '&& tar -xzf - -C "$d" && echo "$d"'], input=buffer.getvalue(), capture_output=True,
                                timeout=bound)
    except subprocess.TimeoutExpired:
        raise Refused(f"staging on {host} had not finished after {bound} s") from None
    stage = staged.stdout.decode().strip()
    if staged.returncode or not stage.startswith("/"):
        raise Refused(f"staging on {host} failed: {staged.stderr.decode().strip() or 'ssh exited ' + str(staged.returncode)}")
    script = shlex.quote(f"{stage}/{PAYLOAD[0]}")
    if lima is not None:
        args = args + ["--lima-tarball", f"{stage}/{LIMA_STAGED}"]
    # /usr/bin/python3 asks for the Command Line Tools in a window when they are missing: checked first.
    command = (f"if xcode-select -p >/dev/null 2>&1; then sudo /usr/bin/python3 -I {script} {' '.join(map(shlex.quote, args))}; "
               "rc=$?; else echo 'fleet-mac: refused: this Mac has no Python until its Command Line Tools are installed: run "
               f"xcode-select --install at its screen, then this again' >&2; rc=1; fi; rm -rf {shlex.quote(stage)}; exit $rc")
    return subprocess.run(["ssh", "-t", host, command]).returncode


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", help="an ssh target to run this on, as an admin there")
    verbs = parser.add_subparsers(dest="verb", required=True)
    joining = verbs.add_parser("join", help="join this Mac to the fleet")
    joining.add_argument("repo", help="owner/name")
    joining.add_argument("--lima-tarball", help="the pinned Lima tarball for the CI kit, rather than downloading it")
    verbs.add_parser("hand-back", help="hand this Mac back")
    args = parser.parse_args(argv)
    try:
        if args.host:
            if args.verb == "join":
                return remote(args.host, ["join", args.repo], carried_lima(args.lima_tarball))
            return remote(args.host, ["hand-back"])
        return join(args.repo, args.lima_tarball) if args.verb == "join" else hand_back()
    except (Refused, OSError, ValueError) as error:
        print(f"fleet-mac: refused: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
