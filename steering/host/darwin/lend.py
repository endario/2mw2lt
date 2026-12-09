#!/usr/bin/env python3
"""Lend this Mac to the fleet, or hand it back, in one command (doc 209 §4.1, §4.9).

    sudo python3 lend.py lend <owner>/<name>     as an admin, on the Mac
    sudo python3 lend.py hand-back
    python3 lend.py --host <ssh target> lend <owner>/<name>
                                                 from another machine: the same, run there over ssh

Lending makes the hidden service user _2mw2lt, installs its toolchain, the plugin and the machine's
agent as that user, and the boot job. It stops only for what is the person's: the device-code
approval and a Claude account. Handing back lets the platform retire the machine's sessions and
revoke its admission, disposes of every kept image, and removes the boot job and the user with its
home. Nothing either does reaches into the lending login's home.
"""
from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "steering"))
from atomic_file import write_atomic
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
MARKETPLACE, PLUGIN = "endario/2mw2lt", "2mw2lt@2mw2lt"
PYTHON = "3.13"
# A hang guard for each fetch-and-install step, never a speed bound. The machine's install is not
# bounded here: it waits on a person's approval and bounds its own children.
FETCH = 1800
STAGE = 300
# What --host carries to the Mac: this script and everything it reads.
PAYLOAD = ("steering/host/darwin/lend.py", "steering/host/darwin/service_account.py", "steering/atomic_file.py",
           "steering/host/runtime-tools.sh", "skills/install/mac-agent-boot.sh")
# A repository as GitHub names one, as install.py's machine-only install takes it.
REPO = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}/[A-Za-z0-9._-]{1,100}")


def say(step, text):
    print(f"lend: {step}: {text}", flush=True)


def refuse_host():
    if sys.platform != "darwin":
        raise Refused("only a Mac is lent this way")
    if os.geteuid() != 0:
        raise Refused("it runs as root: run it with sudo, as an admin of this Mac")


def lending_login():
    """The admin who ran sudo: the login whose home the service user must be shut out of."""
    name = os.environ.get("SUDO_USER", "")
    if not name or name == "root":
        raise Refused("it names the lending login by sudo's SUDO_USER, and there is none: run it with sudo from that login")
    login = read_user(name)
    if login is None:
        raise Refused(f"the lending login {name} does not read from the directory")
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


def shut_out(account, lender):
    """Prove the service user cannot enter the lending home, adding nothing to it (doc 209 §4.1)."""
    try:
        prove_home_boundary(account, lender)
    except Refused:
        raise Refused(f"{ACCOUNT} can reach into {lender['home']}, the lending login's home. Closing it is an ACL on "
                      "that home, which only the lending person decides; with their word, run "
                      f"sudo chmod +a 'user:{ACCOUNT} deny list,search' {lender['home']}, then run this again") from None
    say("boundary", f"{ACCOUNT} is refused entry to {lender['home']}, which nothing here changed")


def as_service(account, argv, step, *, stdin=None, timeout=None):
    """Run argv as the service user with its own home, its output passed through as it comes; a step
    given a timeout is ended past it."""
    home = str(account["home"])
    env = {"HOME": home, "USER": ACCOUNT, "LOGNAME": ACCOUNT, "SHELL": "/bin/bash",
           "PATH": f"{home}/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"}
    for name in ("LANG", "TERM", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy"):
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


def lend(repo):
    refuse_host()
    if not REPO.fullmatch(repo):
        raise Refused(f"{repo} is not a repository as GitHub names one, owner/name")
    lender = lending_login()
    account = service_account()
    shut_out(account, lender)
    root = toolchain(account)
    # A hand-back that stopped partway leaves its record, which a lend that stops before here must keep: the
    # install below admits the machine anew, and only then is the record stale.
    forget_taken_back()
    say("agent", "installing this machine's agent as the service user; give the page and code it prints to "
                 "the team's owner, who approves it at their own desk")
    as_service(account, [str(account["home"] / ".local/bin/python3"), str(root / "steering/enroll/install.py"),
                         "--machine-only", repo], "the machine's install")
    if subprocess.run(["/bin/bash", str(BOOT), ACCOUNT]).returncode:
        raise Refused("writing the boot job failed; what it said is above, and running this again resumes")
    say("lent", f"this Mac serves {repo} as {ACCOUNT}. What is still the person's: a Claude account, as a "
                f"0600 file {account['home']}/.config/claude-token-<name>.env owned by {ACCOUNT}, holding "
                "CLAUDE_CODE_OAUTH_TOKEN, CLAUDE_ACCOUNT_UUID and CLAUDE_ORGANIZATION_UUID (doc 209 §4.5)")
    return 0


def agent_binary(account):
    """The service user's active agent release's `2mw2lt`, as build-machine.sh places it, or None."""
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(os.uname().machine, os.uname().machine)
    path = account["home"] / ".local/share/2mw2lt-agent/current/bin" / f"darwin-{arch}" / "2mw2lt"
    return path if path.is_file() else None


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
    """With no agent release, a lend that stopped partway: the install admits the machine before it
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
        say("handed back", "nothing of the fleet's is on this Mac")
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
            # until it has, nothing below is touched.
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
        for scratch in (Path("/private/tmp") / f"claude-{record['uid']}", Path("/private/tmp") / f"cc-socks-{record['uid']}"):
            remove_owned(scratch, record["uid"])
    remove_boot_job()
    native(["/usr/bin/dscl", ".", "-delete", f"{RECORDS}/{ACCOUNT}"])
    if group_id() is not None:
        native(["/usr/bin/dscl", ".", "-delete", "/Groups/" + ACCOUNT])
    forget_taken_back()
    say("handed back", f"{ACCOUNT}, its home and its boot job are gone, {outcome}")
    return 0


def remote(host, args):
    """Carry PAYLOAD to host over ssh and run this there with sudo; the stage goes when it ends."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name in PAYLOAD:
            archive.add(str(ROOT / name), arcname=name)
    try:
        staged = subprocess.run(["ssh", host, 'umask 077 && d=$(mktemp -d "${TMPDIR:-/tmp}/2mw2lt-lend.XXXXXX") '
                                 '&& tar -xzf - -C "$d" && echo "$d"'], input=buffer.getvalue(), capture_output=True,
                                timeout=STAGE)
    except subprocess.TimeoutExpired:
        raise Refused(f"staging on {host} had not finished after {STAGE} s") from None
    stage = staged.stdout.decode().strip()
    if staged.returncode or not stage.startswith("/"):
        raise Refused(f"staging on {host} failed: {staged.stderr.decode().strip() or 'ssh exited ' + str(staged.returncode)}")
    script = shlex.quote(f"{stage}/{PAYLOAD[0]}")
    # /usr/bin/python3 asks for the Command Line Tools in a window when they are missing: checked first.
    command = (f"if xcode-select -p >/dev/null 2>&1; then sudo /usr/bin/python3 -I {script} {' '.join(map(shlex.quote, args))}; "
               "rc=$?; else echo 'lend: refused: this Mac has no Python until its Command Line Tools are installed: run "
               f"xcode-select --install at its screen, then this again' >&2; rc=1; fi; rm -rf {shlex.quote(stage)}; exit $rc")
    return subprocess.run(["ssh", "-t", host, command]).returncode


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", help="an ssh target to run this on, as an admin there")
    verbs = parser.add_subparsers(dest="verb", required=True)
    verbs.add_parser("lend", help="lend this Mac to the fleet").add_argument("repo", help="owner/name")
    verbs.add_parser("hand-back", help="hand this Mac back")
    args = parser.parse_args(argv)
    try:
        if args.host:
            return remote(args.host, ["lend", args.repo] if args.verb == "lend" else ["hand-back"])
        return lend(args.repo) if args.verb == "lend" else hand_back()
    except (Refused, OSError, ValueError) as error:
        print(f"lend: refused: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
