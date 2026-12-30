"""A limited child process: a fresh interpreter that ends when its parent does.

    child = ChildProcess.start("package.module:function", env={...})
    try:
        child.send({"op": "work"}, payload)
        header, body = child.receive(timeout=30, max_body=1 << 20)
    finally:
        child.kill()

The function is called in the child as ``function(channel)`` and talks back over
the :class:`Channel`: a JSON header and raw bytes, from which nothing constructs
objects.

What every child gets:

* ``python -I``, its own session, only the environment the caller passes, no
  inherited file handles, no core dump;
* it cannot outlive its parent. A small watcher in the child's process group
  reads a pipe only the parent holds, and kills the group when it closes (on
  Linux the kernel also signals the child when its parent goes). This works
  whatever the child is busy with, and reaches the helpers the child started;
* :meth:`ChildProcess.kill` kills that whole group.

A helper started in a session of its own leaves the group; start it with this
module too and it ends with the child that started it.

The caller supplies deadlines. ``memory_limit_bytes`` is a kernel limit on
Linux and has no effect elsewhere; a caller that needs a measure everywhere
reads :meth:`ChildProcess.memory_used_bytes`. Always call ``kill``: a child that
has exited leaves its watcher until then. In a container, run an init process so
that orphaned helpers are reaped. Start children from a long-lived thread (the
Linux parent signal follows the thread that started the child).

Stdlib only.
"""

from __future__ import annotations

import json
import os
import select
import signal
import struct
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from types import FrameType
from typing import Final

_PREFIX: Final = struct.Struct(">II")
_MAX_HEADER: Final = 65536
_CHUNK: Final = 65536

# Runs before any application import, while the interpreter has one thread, so
# that the watcher is a safe fork and nothing can run without it.
_BOOTSTRAP: Final = """
import json, os, resource, signal, sys
spec = json.loads(sys.argv[1])
inward, outward, lifeline = spec["fds"]
signal.signal(signal.SIGUSR1, signal.SIG_IGN)
group = os.getpgrp()
if os.fork() == 0:
    for fd in (inward, outward):
        os.close(fd)
    quiet = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(quiet, fd)
    while os.read(lifeline, 1):
        pass
    os.killpg(group, signal.SIGKILL)
    os._exit(0)
os.close(lifeline)
if sys.platform == "linux":
    import ctypes
    if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0):
        sys.exit(70)
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
if spec["memory"] and sys.platform == "linux":
    resource.setrlimit(resource.RLIMIT_AS, (spec["memory"], spec["memory"]))
sys.path[:0] = spec["path"]
from dotmac_kernel.child_process import _serve
_serve(spec["target"], inward, outward)
"""


class ChildError(RuntimeError):
    """The exchange with a child failed."""


class ChildClosed(ChildError):
    """The other side ended, or sent something this protocol does not allow."""


class ChildTimeout(ChildError):
    """No complete message in time."""


class ChildInterrupted(BaseException):
    """The parent asked the child to stop. Not an `Exception`, so that a broad
    handler in application code does not swallow it."""


def _wait(fd: int, deadline: float | None, *, write: bool = False) -> None:
    remaining = None if deadline is None else deadline - time.monotonic()
    if remaining is not None and remaining <= 0:
        raise ChildTimeout("the deadline passed")
    waiter = select.poll()
    waiter.register(fd, select.POLLOUT if write else select.POLLIN)
    if not waiter.poll(None if remaining is None else remaining * 1000):
        raise ChildTimeout("the deadline passed")


class Channel:
    """One end of the two pipes: framed messages with a JSON header."""

    def __init__(self, inward: int, outward: int) -> None:
        self._inward = inward
        self._outward = outward

    def send(
        self,
        header: Mapping[str, object],
        body: bytes = b"",
        *,
        timeout: float | None = None,
    ) -> None:
        encoded = json.dumps(dict(header)).encode("utf-8")
        if len(encoded) > _MAX_HEADER:
            raise ValueError("the message header is too large")
        data = memoryview(_PREFIX.pack(len(encoded), len(body)) + encoded + body)
        deadline = None if timeout is None else time.monotonic() + timeout
        while data:
            _wait(self._outward, deadline, write=True)
            try:
                # A write no larger than PIPE_BUF cannot block once writable.
                data = data[os.write(self._outward, data[: select.PIPE_BUF]) :]
            except OSError:
                raise ChildClosed("the other side is gone") from None

    def receive(
        self, *, max_body: int, timeout: float | None = None
    ) -> tuple[dict[str, object], bytes]:
        deadline = None if timeout is None else time.monotonic() + timeout
        header_size, body_size = _PREFIX.unpack(self._exactly(_PREFIX.size, deadline))
        if header_size > _MAX_HEADER or body_size > max_body:
            raise ChildClosed("a message larger than allowed")
        try:
            header = json.loads(self._exactly(header_size, deadline))
        except ValueError:
            raise ChildClosed("a header that is not JSON") from None
        if not isinstance(header, dict):
            raise ChildClosed("a header that is not an object")
        return header, self._exactly(body_size, deadline)

    def _exactly(self, size: int, deadline: float | None) -> bytes:
        data = bytearray()
        while len(data) < size:
            _wait(self._inward, deadline)
            try:
                chunk = os.read(self._inward, min(size - len(data), _CHUNK))
            except OSError:
                raise ChildClosed("the other side is gone") from None
            if not chunk:
                raise ChildClosed("the other side is gone")
            data += chunk
        return bytes(data)


def _interrupted(signum: int, frame: FrameType | None) -> None:
    raise ChildInterrupted()


def _serve(target: str, inward: int, outward: int) -> None:
    """The child's side: load `target` and hand it the channel."""
    import importlib

    module_name, _, attribute = target.partition(":")
    function = getattr(importlib.import_module(module_name), attribute)
    signal.signal(signal.SIGUSR1, _interrupted)
    function(Channel(inward, outward))


class ChildProcess:
    """The parent's handle on one child."""

    def __init__(
        self, process: subprocess.Popen[bytes], channel: Channel, fds: tuple[int, ...]
    ) -> None:
        self._process = process
        self._channel = channel
        self._fds = fds
        self._returncode: int | None = None

    @classmethod
    def start(
        cls,
        target: str,
        *,
        env: Mapping[str, str],
        memory_limit_bytes: int | None = None,
        keep_output: bool = False,
    ) -> ChildProcess:
        """Run ``target`` ("package.module:function") in a new child. Its own
        prints and tracebacks are discarded unless ``keep_output``."""
        module_name, separator, attribute = target.partition(":")
        if not (module_name and separator and attribute):
            raise ValueError("a child target is 'package.module:function'")
        child_in, to_child = os.pipe()
        from_child, child_out = os.pipe()
        lifeline, held = os.pipe()
        spec = {
            "target": target,
            "fds": [child_in, child_out, lifeline],
            "memory": memory_limit_bytes,
            "path": sys.path,
        }
        output = None if keep_output else subprocess.DEVNULL
        try:
            process = subprocess.Popen(  # noqa: S603 - fixed program, no shell
                [sys.executable, "-I", "-c", _BOOTSTRAP, json.dumps(spec)],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=output,
                env=dict(env),
                close_fds=True,
                pass_fds=(child_in, child_out, lifeline),
                start_new_session=True,
            )
        except BaseException:
            for fd in (to_child, from_child, held):
                os.close(fd)
            raise
        finally:
            for fd in (child_in, child_out, lifeline):
                os.close(fd)
        return cls(process, Channel(from_child, to_child), (to_child, from_child, held))

    @property
    def pid(self) -> int:
        return self._process.pid

    def fileno(self) -> int:
        """Readable when the child has sent something or ended."""
        return self._channel._inward

    def alive(self) -> bool:
        return self._returncode is None and self._process.poll() is None

    def send(
        self,
        header: Mapping[str, object],
        body: bytes = b"",
        *,
        timeout: float | None = 30,
    ) -> None:
        self._open()
        self._channel.send(header, body, timeout=timeout)

    def receive(
        self, *, timeout: float, max_body: int
    ) -> tuple[dict[str, object], bytes]:
        self._open()
        return self._channel.receive(max_body=max_body, timeout=timeout)

    def _open(self) -> None:
        if self._returncode is not None:
            raise ChildClosed("the child has been killed")

    def interrupt(self) -> None:
        """Raise :class:`ChildInterrupted` in the child's main thread. A child
        that has not reached its function yet ignores it."""
        if self.alive():
            try:
                os.kill(self._process.pid, signal.SIGUSR1)
            except ProcessLookupError:
                pass

    def kill(self) -> int:
        """Kill the child's whole group and wait. Safe to repeat. Returns the
        child's exit status (negative: the signal that ended it)."""
        if self._returncode is None:
            # The group outlives the child while its watcher lives, so the
            # number cannot have been given to anyone else.
            try:
                os.killpg(self._process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            self._returncode = self._process.wait()
            for fd in self._fds:
                os.close(fd)
        return self._returncode

    def memory_used_bytes(self) -> int:
        """Resident memory of the child and its group; 0 once it is gone."""
        if self._returncode is not None:
            return 0
        if sys.platform == "linux":
            return _linux_group_memory(self._process.pid)
        listing = subprocess.run(  # noqa: S603 - fixed program
            ["/bin/ps", "-A", "-o", "pgid=,rss="],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        rows = (line.split() for line in listing.splitlines())
        return 1024 * sum(
            int(row[1]) for row in rows if row and int(row[0]) == self._process.pid
        )

    def __enter__(self) -> ChildProcess:
        return self

    def __exit__(self, *exc: object) -> None:
        self.kill()


def _linux_group_memory(group: int) -> int:
    pages = 0
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            # After the parenthesised name: state ppid pgrp ... rss is 22nd.
            fields = stat.read_text().rpartition(")")[2].split()
        except OSError:
            continue
        if int(fields[2]) == group:
            pages += int(fields[21])
    return pages * os.sysconf("SC_PAGE_SIZE")


__all__ = [
    "Channel",
    "ChildClosed",
    "ChildError",
    "ChildInterrupted",
    "ChildProcess",
    "ChildTimeout",
]
