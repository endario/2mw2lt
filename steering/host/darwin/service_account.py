#!/usr/bin/env python3
"""The darwin service account: one hidden, login-disabled macOS user with its own group and a private
home, proved unable to enter another login's home. The CI runner's provisioner and the lent machine's
both make theirs here (doc 209 §4.1)."""
from __future__ import annotations

import os
from pathlib import Path
import plistlib
import re
import subprocess
import uuid

USERS = Path("/Users")
# The directory service's user records, a namespace of their own that only shares the homes' spelling.
RECORDS = "/Users"


class Refused(RuntimeError):
    pass


def run_as_account(argv, uid, gid, home, cwd, extra_env=None):
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
    env.update(extra_env or {})
    result = subprocess.run(argv, user=uid, group=gid, extra_groups=[], env=env, cwd=cwd,
                            capture_output=True, text=True)
    if result.returncode:
        raise Refused(f"account command failed: {Path(argv[0]).name}; inspect local runner diagnostics")
    return result


def native(argv, *, missing=False):
    result = subprocess.run(argv, capture_output=True)
    if result.returncode:
        if missing and b"eDSRecordNotFound" in result.stdout + result.stderr:
            return None
        identifier = None
        if Path(argv[0]).name == "dscl":
            identifier = re.search(rb"(?m)^<dscl_cmd> DS Error: -?[0-9]+ \((eDS[A-Za-z]{1,64})\)$",
                                   result.stdout + b"\n" + result.stderr)
        detail = "; " + identifier.group(1).decode("ascii") if identifier else ""
        raise Refused(f"native command failed: {Path(argv[0]).name}; exit {result.returncode}{detail}")
    return result.stdout


def one(record, name):
    values = record.get("dsAttrTypeStandard:" + name, [])
    if len(values) != 1:
        raise Refused(f"missing or ambiguous account attribute: {name}")
    return values[0]


def read_user(name, *, authority=False):
    fields = ["UniqueID", "PrimaryGroupID", "NFSHomeDirectory", "UserShell", "GeneratedUID"]
    if authority:
        fields.append("AuthenticationAuthority")
    raw = native(["/usr/bin/dscl", "-plist", ".", "-read", f"{RECORDS}/{name}", *fields], missing=True)
    if raw is None:
        return None
    record = plistlib.loads(raw)
    if authority and not record.get("dsAttrTypeStandard:NFSHomeDirectory"):
        return {"name": name, "unfinished": True, "shell": record.get("dsAttrTypeStandard:UserShell", []),
                "authority": record.get("dsAttrTypeStandard:AuthenticationAuthority", [])}
    return {"name": name, "uid": int(one(record, "UniqueID")), "gid": int(one(record, "PrimaryGroupID")),
            "home": Path(one(record, "NFSHomeDirectory")), "shell": one(record, "UserShell"),
            "uuid": one(record, "GeneratedUID"),
            "authority": record.get("dsAttrTypeStandard:AuthenticationAuthority", [])}


def login_disabled(name):
    # The directory's answer, not a reading of the record: only root reads another user's
    # AuthenticationAuthority, and root and other users read its Password differently.
    result = subprocess.run(["/usr/bin/dscl", ".", "-authonly", name, uuid.uuid4().hex], capture_output=True)
    return result.returncode != 0 and b"(eDSAuthAccountDisabled)" in result.stdout + result.stderr


def checked_path(path, uid=None, *, private=False):
    path = Path(path)
    for parent in (path, *path.parents):
        if parent.is_symlink():
            raise Refused(f"symlinked path refused: {path}")
    if path.exists():
        stat = path.stat()
        if uid is not None and stat.st_uid != uid:
            raise Refused(f"foreign path owner: {path}")
        if uid == 0 and stat.st_mode & 0o022:
            raise Refused(f"privileged path is writable by another identity: {path}")
        if private and stat.st_mode & 0o077:
            raise Refused(f"service home is not private: {path}")
    return path


def create(name, unfinished=None, *, system=False):
    """Make the service account `name`, or finish the record an interrupted run left on its group's id
    (`unfinished`). A `system` account takes an id below 500, which keeps it off the login window."""
    used, others = set(), set()
    for kind, attribute in (("Users", "UniqueID"), ("Groups", "PrimaryGroupID")):
        rows = native(["/usr/bin/dscl", ".", "-list", "/" + kind, attribute]).decode().splitlines()
        for row in rows:
            try:
                used.add(int(row.rsplit(None, 1)[-1]))
                if kind == "Users" and row.split()[0] != name:
                    others.add(int(row.rsplit(None, 1)[-1]))
            except ValueError:
                raise Refused("cannot allocate an identity from ambiguous directory records")
    if unfinished:
        # Finish the record an interrupted run left, on the group it already made.
        uid = unfinished["gid"]
        if uid in others:
            raise Refused(f"another user holds the id of the {name} group; inspect it with dscl before retrying")
        records = []
    else:
        free = (value for value in (range(400, 500) if system else range(501, 60000)) if value not in used)
        uid = next(free, None)
        if uid is None:
            raise Refused("no free id is left for the service account")
        group = native(["/usr/bin/dscl", "-plist", ".", "-read", "/Groups/" + name, "PrimaryGroupID"], missing=True)
        if group is not None:
            raise Refused("a group exists without the expected service account; repair it before retrying")
        records = [("/Groups/" + name, {"PrimaryGroupID": str(uid), "GeneratedUID": str(uuid.uuid4())})]
    # The directory gives a new user record its GeneratedUID. The home comes last: a record without
    # one is an interrupted run, which inspect hands back here to finish.
    user = {"UniqueID": str(uid), "PrimaryGroupID": str(uid), "UserShell": "/usr/bin/false", "IsHidden": "1"}
    for record, values in records + [(f"{RECORDS}/{name}", user)]:
        for key, value in values.items():
            native(["/usr/bin/dscl", ".", "-create", record, key, value])
    # On macOS 15.7 this write lands and dscl still exits 40 (eDSPermissionError); whether it took
    # is the directory's verdict below.
    try:
        native(["/usr/bin/dscl", ".", "-create", f"{RECORDS}/{name}", "AuthenticationAuthority", ";DisabledUser;"])
    except Refused as error:
        if not str(error).endswith("; eDSPermissionError"):
            raise
    native(["/usr/bin/dscl", ".", "-create", f"{RECORDS}/{name}", "NFSHomeDirectory", str(USERS / name)])
    home = USERS / name
    home.mkdir(mode=0o700)
    os.chown(home, uid, uid)
    account = read_user(name, authority=True)
    if account is None or account.get("unfinished") or account["uid"] != uid or account["gid"] != uid:
        raise Refused("new account identity did not read back")
    if not login_disabled(name):
        raise Refused(f"the directory does not answer {name}'s login as disabled")
    return account


def prove_home_boundary(account, legacy):
    probe = '''import errno, os, sys
from pathlib import Path
home, protected = map(Path, sys.argv[1:])
assert home.is_dir() and os.access(home, os.R_OK | os.W_OK | os.X_OK)
try:
    os.chdir(protected)
except PermissionError as error:
    assert error.errno == errno.EACCES
else:
    raise SystemExit("protected home was traversable")
try:
    (protected / ".ssh").stat()
except PermissionError as error:
    assert error.errno == errno.EACCES
else:
    raise SystemExit("protected child was accessible")
'''
    run_as_account(["/usr/bin/python3", "-c", probe, str(account["home"]), str(legacy["home"])],
                   account["uid"], account["gid"], account["home"], account["home"])
