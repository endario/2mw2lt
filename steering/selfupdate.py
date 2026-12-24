"""The agent release a workspace's door states (doc 147 §3-§4): whether what it states can be
checked, and the fetch of the package against it."""
from __future__ import annotations

import asyncio
import hashlib
import re
import shutil
import tarfile
from pathlib import Path


class Refused(Exception):
    """A package that is not the release its door stated."""


class BuildFailed(Exception):
    """A fetched release that could not be put in place."""


SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def valid(target) -> bool:
    """A target whose sha may name a path and whose digest and size can be checked."""
    return (isinstance(target, dict) and isinstance(target.get("sha"), str) and bool(SHA.fullmatch(target["sha"]))
            and isinstance(target.get("digest"), str) and bool(DIGEST.fullmatch(target["digest"]))
            and type(target.get("bytes")) is int and target["bytes"] > 0)


def _clear(*paths: Path) -> None:
    for path in paths:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)


def paced_retry_after(response) -> int | None:
    """The server's pacing on a transient package refusal: a positive whole-second Retry-After
    on 503. Anything else is the permanent refusal the fetch has always counted."""
    if getattr(response, "status_code", None) != 503:
        return None
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    try:
        value = headers.get("Retry-After")
    except AttributeError:
        value = None
    try:
        seconds = int(str(value or "").strip())
    except ValueError:
        return None
    return seconds if seconds > 0 else None


async def fetch(stream, door: str, target: dict, root: Path, log=None) -> Path:
    """The package `door` stated, checked against its digest and size, unpacked beside the
    releases as `.<sha>.part`, which is never taken for a release. `stream(path)` opens a GET on
    that door with the workspace's own credential."""
    sha = target["sha"]
    say = print if log is None else log
    releases = root / "releases"
    releases.mkdir(parents=True, exist_ok=True)
    part, archive = releases / f".{sha}.part", releases / f".{sha}.tar.gz.part"
    _clear(part, archive)
    digest, size = hashlib.sha256(), 0
    try:
        while True:
            async with stream(f"/steering/agent/package/{sha}") as r:
                retry = paced_retry_after(r)
                if retry is None:
                    if r.status_code != 200:
                        raise Refused(f"{door} answered {r.status_code} for the package of {sha}")
                    with open(archive, "wb") as out:
                        async for chunk in r.aiter_bytes():
                            digest.update(chunk); size += len(chunk)
                            out.write(chunk)
                    break
            say(f"the door is pacing downloads, asking again in {retry}s")
            await asyncio.sleep(retry)
        if size != target["bytes"] or f"sha256:{digest.hexdigest()}" != target["digest"]:
            raise Refused(f"the package of {sha} is not the one {door} stated")
        await asyncio.to_thread(_unpack, archive, part)
        try:
            revision = (part / "REVISION").read_text().strip()
        except OSError:
            revision = ""
        if revision != sha:
            raise Refused(f"the package of {sha} has REVISION {revision or 'missing'}")
    except BaseException:
        _clear(part)
        raise
    finally:
        _clear(archive)
    return part


def _unpack(archive: Path, part: Path) -> None:
    part.mkdir()
    with tarfile.open(archive) as tar:
        tar.extractall(part, filter="data")  # no member lands outside the part
