from __future__ import annotations

import errno
import fcntl
import os
import sys


def durable_sync(fd: int) -> None:
    """Force file data to stable storage.

    On macOS, fsync() does not flush the drive's write cache; F_FULLFSYNC does.
    Fall back to fsync() where the filesystem does not support F_FULLFSYNC.
    """
    if sys.platform == "darwin":
        try:
            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
            return
        except OSError as exc:
            if exc.errno not in (errno.ENOTTY, errno.ENOTSUP, errno.EINVAL):
                raise
    os.fsync(fd)


def sync_dir(path: str | os.PathLike[str]) -> None:
    """Make directory entries (file creations, renames) durable."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)