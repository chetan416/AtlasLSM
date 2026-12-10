"""The only module that touches the filesystem.

Every other module does I/O through a `Storage`, so tests can swap in `SimStorage`,
which keeps files in memory, tracks what has been synced, can fail any call on demand,
and can simulate a power loss (ADR 0005, assumptions A1-A5).

A Storage is bound to one flat directory. Names are plain file names, never paths.
"""
from __future__ import annotations

import errno
import fcntl
import os
import random
import sys
from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import dataclass, field


def _check_name(name: str) -> str:
    if not name or name in (".", "..") or "/" in name or "\0" in name:
        raise ValueError(f"invalid file name: {name!r}")
    return name


class AppendFile(ABC):
    """A file opened for appending. Writes go to the end; nothing is buffered in-process."""

    @abstractmethod
    def append(self, data: bytes) -> None:
        """Write all of `data`, or raise. A raise may leave a prefix of `data` written."""

    @abstractmethod
    def sync(self) -> None:
        """Make everything appended so far durable (survives power loss)."""

    @abstractmethod
    def close(self) -> None: ...


class Storage(ABC):
    @abstractmethod
    def open_append(self, name: str) -> AppendFile:
        """Open `name` for appending, creating it if missing.

        Creating a file is a directory change: it is durable only after `sync_dir()`.
        """

    @abstractmethod
    def read(self, name: str) -> bytes: ...

    @abstractmethod
    def truncate(self, name: str, size: int) -> None:
        """Cut the file to `size` bytes and make the new length durable."""

    @abstractmethod
    def rename(self, src: str, dst: str) -> None:
        """Atomically replace `dst` with `src`. Durable only after `sync_dir()`."""

    @abstractmethod
    def remove(self, name: str) -> None:
        """Delete `name`. Durable only after `sync_dir()`."""

    @abstractmethod
    def exists(self, name: str) -> bool: ...

    @abstractmethod
    def list(self) -> list[str]:
        """Names of all files, sorted."""

    @abstractmethod
    def sync_dir(self) -> None:
        """Make all earlier creates, renames and removes durable."""


# --------------------------------------------------------------------------- real I/O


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


class _OsAppendFile(AppendFile):
    def __init__(self, path: str) -> None:
        self._fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        self._closed = False

    def append(self, data: bytes) -> None:
        view = memoryview(data)
        while view:  # os.write may write fewer bytes than asked
            written = os.write(self._fd, view)
            if written == 0:
                raise OSError(errno.EIO, "os.write wrote 0 bytes")
            view = view[written:]

    def sync(self) -> None:
        durable_sync(self._fd)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            os.close(self._fd)


class OsStorage(Storage):
    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = os.fspath(root)

    def _path(self, name: str) -> str:
        return os.path.join(self.root, _check_name(name))

    def open_append(self, name: str) -> AppendFile:
        return _OsAppendFile(self._path(name))

    def read(self, name: str) -> bytes:
        fd = os.open(self._path(name), os.O_RDONLY)
        try:
            chunks = []
            while chunk := os.read(fd, 1 << 20):
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(fd)

    def truncate(self, name: str, size: int) -> None:
        fd = os.open(self._path(name), os.O_WRONLY)
        try:
            os.ftruncate(fd, size)
            durable_sync(fd)
        finally:
            os.close(fd)

    def rename(self, src: str, dst: str) -> None:
        os.replace(self._path(src), self._path(dst))

    def remove(self, name: str) -> None:
        os.remove(self._path(name))

    def exists(self, name: str) -> bool:
        return os.path.isfile(self._path(name))

    def list(self) -> list[str]:
        return sorted(e.name for e in os.scandir(self.root) if e.is_file())

    def sync_dir(self) -> None:
        fd = os.open(self.root, os.O_RDONLY)
        try:
            durable_sync(fd)
        finally:
            os.close(fd)


# --------------------------------------------------------------------------- simulation


class SimCrashedError(RuntimeError):
    """The SimStorage this handle belongs to has crashed; use the storage crash() returned."""


@dataclass
class _Inode:
    data: bytearray = field(default_factory=bytearray)
    durable: bytes = b""  # content guaranteed to survive a crash

    def apply_sync(self) -> None:
        self.durable = bytes(self.data)


@dataclass
class _Fault:
    op: str
    nth: int  # 1-based: fail the nth call of `op` counted from when the fault was set
    keep: int | None  # for "append": bytes written before failing (a short write)


class _SimAppendFile(AppendFile):
    def __init__(self, storage: SimStorage, inode: _Inode) -> None:
        self._storage = storage
        self._inode = inode
        self._closed = False

    def append(self, data: bytes) -> None:
        self._check()
        fault = self._storage._hit("append")
        if fault is not None:
            keep = len(data) // 2 if fault.keep is None else min(fault.keep, len(data))
            self._inode.data += data[:keep]
            raise OSError(errno.EIO, "injected append failure")
        self._inode.data += data

    def sync(self) -> None:
        self._check()
        if self._storage._hit("sync") is not None:
            raise OSError(errno.EIO, "injected sync failure")
        self._inode.apply_sync()

    def close(self) -> None:
        self._closed = True

    def _check(self) -> None:
        if self._closed:
            raise ValueError("I/O on closed file")
        self._storage._check_alive()


class SimStorage(Storage):
    """In-memory storage that models what survives power loss.

    - File data: after a crash, a file keeps its synced content plus a random prefix
      (possibly torn mid-record) of what was appended after the last sync. Appends are
      the only unsynced data change; truncate() is durable, as on real storage.
    - Directory: creates, renames and removes survive only after sync_dir(). A crash
      keeps a random prefix of the directory changes made since the last sync_dir().
    - Faults: `fail("sync", nth=3)` makes the 3rd sync from now raise OSError.
    - `calls` counts every operation, so tests can check when syncs happen.
    """

    def __init__(self) -> None:
        self._dir: dict[str, _Inode] = {}
        self._durable_dir: dict[str, _Inode] = {}
        self._dir_log: list[tuple[str, str, str | None, _Inode | None]] = []
        self._faults: list[_Fault] = []
        self._crashed = False
        self.calls: Counter[str] = Counter()

    # -- fault injection

    def fail(self, op: str, nth: int = 1, *, keep: int | None = None) -> None:
        if op not in {"append", "sync", "sync_dir", "truncate", "rename", "remove", "open_append"}:
            raise ValueError(f"unknown op: {op}")
        self._faults.append(_Fault(op, self.calls[op] + nth, keep))

    def _hit(self, op: str) -> _Fault | None:
        self.calls[op] += 1
        for fault in self._faults:
            if fault.op == op and fault.nth == self.calls[op]:
                self._faults.remove(fault)
                return fault
        return None

    def _check_alive(self) -> None:
        if self._crashed:
            raise SimCrashedError("storage has crashed")

    def _inode(self, name: str) -> _Inode:
        try:
            return self._dir[_check_name(name)]
        except KeyError:
            raise FileNotFoundError(errno.ENOENT, "no such file", name) from None

    # -- Storage interface

    def open_append(self, name: str) -> AppendFile:
        self._check_alive()
        _check_name(name)
        if self._hit("open_append") is not None:
            raise OSError(errno.EIO, "injected open failure")
        inode = self._dir.get(name)
        if inode is None:
            inode = _Inode()
            self._dir[name] = inode
            self._dir_log.append(("create", name, None, inode))
        return _SimAppendFile(self, inode)

    def read(self, name: str) -> bytes:
        self._check_alive()
        self.calls["read"] += 1
        return bytes(self._inode(name).data)

    def truncate(self, name: str, size: int) -> None:
        self._check_alive()
        inode = self._inode(name)
        if self._hit("truncate") is not None:
            raise OSError(errno.EIO, "injected truncate failure")
        del inode.data[size:]
        inode.data.extend(bytes(size - len(inode.data)))  # extending pads with zeros
        inode.apply_sync()

    def rename(self, src: str, dst: str) -> None:
        self._check_alive()
        inode = self._inode(src)
        _check_name(dst)
        if self._hit("rename") is not None:
            raise OSError(errno.EIO, "injected rename failure")
        del self._dir[src]
        self._dir[dst] = inode
        self._dir_log.append(("rename", src, dst, inode))

    def remove(self, name: str) -> None:
        self._check_alive()
        self._inode(name)
        if self._hit("remove") is not None:
            raise OSError(errno.EIO, "injected remove failure")
        del self._dir[name]
        self._dir_log.append(("remove", name, None, None))

    def exists(self, name: str) -> bool:
        self._check_alive()
        return _check_name(name) in self._dir

    def list(self) -> list[str]:
        self._check_alive()
        return sorted(self._dir)

    def sync_dir(self) -> None:
        self._check_alive()
        if self._hit("sync_dir") is not None:
            raise OSError(errno.EIO, "injected sync_dir failure")
        self._durable_dir = dict(self._dir)
        self._dir_log.clear()

    # -- crash simulation

    def crash(self, rng: random.Random) -> SimStorage:
        """Simulate power loss. Returns the storage as found after reboot.

        This storage and every handle opened from it become unusable.
        """
        self._check_alive()
        self._crashed = True

        directory = dict(self._durable_dir)
        for op, name, dst, inode in self._dir_log[: rng.randint(0, len(self._dir_log))]:
            if op == "create":
                directory[name] = inode
            elif op == "rename":
                directory[dst] = directory.pop(name)
            else:
                del directory[name]

        after = SimStorage()
        survived: dict[int, _Inode] = {}  # one inode may appear under several names
        for name, inode in directory.items():
            if id(inode) not in survived:
                durable = inode.durable
                assert inode.data.startswith(durable), "unsynced change other than append"
                extra = len(inode.data) - len(durable)
                content = bytes(inode.data[: len(durable) + rng.randint(0, extra)])
                survived[id(inode)] = _Inode(bytearray(content), content)
            after._dir[name] = survived[id(inode)]
        after._durable_dir = dict(after._dir)
        return after
