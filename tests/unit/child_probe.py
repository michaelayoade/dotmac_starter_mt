"""Functions the child-process tests run in a child, by import path."""

from __future__ import annotations

import os
import subprocess
import sys
import time

from dotmac_kernel.child_process import Channel, ChildInterrupted, ChildProcess

from tests.tree_paths import isolated_python


def _sleeper() -> subprocess.Popen:
    return subprocess.Popen(  # noqa: S603 - fixed argv
        isolated_python("import time; time.sleep(120)")
    )


def echo(channel: Channel) -> None:
    header, body = channel.receive(max_body=1 << 22)
    channel.send(header, body)
    channel.receive(max_body=1)


def surroundings(channel: Channel) -> None:
    import resource

    header, _ = channel.receive(max_body=1)
    try:
        os.fstat(int(str(header["fd"])))
        inherited = True
    except OSError:
        inherited = False
    channel.send(
        {
            "env": dict(os.environ),
            "inherited": inherited,
            "core": resource.getrlimit(resource.RLIMIT_CORE)[0],
            "session_leader": os.getsid(0) == os.getpid(),
            "isolated": sys.flags.isolated,
        }
    )
    channel.receive(max_body=1)


def with_helper_busy(channel: Channel) -> None:
    """Start a helper, then hold the interpreter lock for ever."""
    helper = _sleeper()
    channel.send({"child": os.getpid(), "helper": helper.pid})
    sum(range(10**15))


def with_helper(channel: Channel) -> None:
    helper = _sleeper()
    channel.send({"child": os.getpid(), "helper": helper.pid})
    time.sleep(120)


def nested(channel: Channel) -> None:
    """A child that runs a child of its own, as a task running a renderer."""
    inner = ChildProcess.start(f"{__name__}:with_helper", env=dict(os.environ))
    header, _ = inner.receive(timeout=30, max_body=1)
    channel.send({"child": os.getpid(), **{f"inner_{k}": v for k, v in header.items()}})
    time.sleep(120)


def interruptible(channel: Channel) -> None:
    channel.send({"ready": True})
    try:
        while True:
            try:
                time.sleep(0.05)
            except Exception:  # noqa: S110 - application code swallowing errors
                pass
    except ChildInterrupted:
        channel.send({"cleaned": True})


def crash(channel: Channel) -> None:
    os._exit(3)


def hungry(channel: Channel) -> None:
    header, _ = channel.receive(max_body=1)
    held = bytearray(int(str(header["bytes"])))
    for offset in range(0, len(held), 4096):
        held[offset] = 1
    channel.send({"held": len(held)})
    channel.receive(max_body=1)
