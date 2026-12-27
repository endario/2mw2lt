"""Durable whole-file publication without daemon or enrollment dependencies."""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path


def fsync_dir(d: Path, *, observe=None) -> None:
    fd = os.open(d, os.O_RDONLY)
    try:
        if observe is not None:
            observe("fsync_dir")
        os.fsync(fd)
    finally:
        os.close(fd)


def write_atomic(path: Path, data: str | bytes, mode: int | None = None,
                 *, overwrite: bool = True, observe=None) -> None:
    """Publish complete data durably; exclusive publication raises FileExistsError on a winner.

    `mode` is exact; when absent, a replaced file keeps its own and a new one takes the umask's.
    `observe` reports each sync boundary.
    """
    if mode is None and overwrite:
        try:
            mode = stat.S_IMODE(os.stat(path).st_mode)
        except FileNotFoundError:
            pass
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp")
    try:
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666 if mode is None else mode)
        with os.fdopen(fd, "wb") as f:
            if mode is not None:
                os.fchmod(f.fileno(), mode)
            f.write(data.encode() if isinstance(data, str) else data)
            f.flush()
            if observe is not None:
                observe("write_atomic.fsync")
            os.fsync(f.fileno())
        if overwrite:
            os.replace(tmp, path)
        else:
            os.link(tmp, path)
            tmp.unlink()
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    fsync_dir(path.parent, observe=observe)

def write_atomic_at(dir_fd: int, name: str, data: str | bytes, mode: int | None = None) -> None:
    """The same durable whole-file publication relative to a directory the caller already holds
    open, for stores whose parent must not be resolved again (#10857)."""
    tmp = f".{name}.{os.getpid()}.{os.urandom(4).hex()}.tmp"
    try:
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                     0o666 if mode is None else mode, dir_fd=dir_fd)
        with os.fdopen(fd, "wb") as f:
            if mode is not None:
                os.fchmod(f.fileno(), mode)
            f.write(data.encode() if isinstance(data, str) else data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=dir_fd)
        except FileNotFoundError:
            pass
        raise
    os.fsync(dir_fd)


if __name__ == "__main__":   # atomic_file.py <path>: publishes stdin there, readable by its owner alone
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit("usage: atomic_file.py <path>, with the text on stdin")
    write_atomic(Path(sys.argv[1]), sys.stdin.read(), 0o600)
