"""Real processes: what a child gets, and what ends it."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from dotmac_kernel.child_process import (
    ChildClosed,
    ChildProcess,
    ChildTimeout,
)

ROOT = Path(__file__).resolve().parents[2]
PROBE = "tests.unit.child_probe"


def _start(name: str, **kwargs: object) -> ChildProcess:
    kwargs.setdefault("env", {"LANG": "C.UTF-8"})
    return ChildProcess.start(f"{PROBE}:{name}", **kwargs)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _importable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(ROOT))


def _running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    if sys.platform == "linux":
        # A dead process nobody has reaped yet is not running.
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            return False
        return stat.rpartition(")")[2].split()[0] != "Z"
    return True


def _gone(*pids: int) -> None:
    deadline = time.monotonic() + 15
    while any(_running(pid) for pid in pids):
        assert time.monotonic() < deadline, f"still running: {pids}"
        time.sleep(0.05)


def test_a_message_and_its_bytes_go_both_ways() -> None:
    body = os.urandom(1 << 21)
    with _start("echo") as child:
        child.send({"op": "x"}, body)
        assert child.receive(timeout=30, max_body=1 << 22) == ({"op": "x"}, body)


def test_the_child_gets_only_what_is_declared(monkeypatch) -> None:
    monkeypatch.setenv("PARENT_SECRET", "s")
    read, write = os.pipe()
    os.set_inheritable(write, True)
    try:
        with _start("surroundings", env={"DECLARED": "1"}) as child:
            child.send({"fd": write})
            seen, _ = child.receive(timeout=30, max_body=1)
    finally:
        os.close(read)
        os.close(write)
    env = seen["env"]
    assert env["DECLARED"] == "1" and "PARENT_SECRET" not in env
    # macOS and the interpreter's C locale coercion add their own names.
    assert set(env) - {"__CF_USER_TEXT_ENCODING", "LC_CTYPE"} == {"DECLARED"}
    assert seen["inherited"] is False
    assert (seen["core"], seen["session_leader"], seen["isolated"]) == (0, True, 1)


def test_no_answer_in_time_is_a_timeout() -> None:
    with _start("echo") as child:
        with pytest.raises(ChildTimeout):
            child.receive(timeout=0.5, max_body=10)


def test_a_child_that_dies_or_overtalks_is_closed() -> None:
    with _start("crash") as child:
        with pytest.raises(ChildClosed):
            child.receive(timeout=30, max_body=10)
        assert child.kill() == 3
    with _start("echo") as child:
        child.send({}, b"x" * 100)
        with pytest.raises(ChildClosed, match="larger"):
            child.receive(timeout=30, max_body=10)


def test_kill_ends_the_child_and_its_helpers_and_can_be_repeated() -> None:
    child = _start("with_helper_busy")
    pids, _ = child.receive(timeout=30, max_body=1)
    assert child.kill() == -signal.SIGKILL
    assert child.kill() == -signal.SIGKILL
    _gone(int(str(pids["child"])), int(str(pids["helper"])))
    assert child.memory_used_bytes() == 0
    with pytest.raises(ChildClosed):
        child.send({})


@pytest.mark.parametrize("behaviour", ["with_helper_busy", "with_helper", "nested"])
def test_a_killed_parent_takes_its_children_with_it(behaviour: str) -> None:
    """Also while the child holds the interpreter lock, and one level down."""
    parent = subprocess.Popen(  # noqa: S603 - fixed argv
        [
            sys.executable,
            "-c",
            "import json, sys, time\n"
            f"sys.path[:0] = {[str(ROOT), *sys.path]!r}\n"
            "from dotmac_kernel.child_process import ChildProcess\n"
            f"child = ChildProcess.start('{PROBE}:{behaviour}', env={{}})\n"
            "print(json.dumps(child.receive(timeout=60, max_body=1)[0]), flush=True)\n"
            "time.sleep(120)\n",
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert parent.stdout is not None
        pids = [int(v) for v in json.loads(parent.stdout.readline()).values()]
        assert all(_running(pid) for pid in pids)
    finally:
        parent.kill()
        parent.wait()
        if parent.stdout is not None:
            parent.stdout.close()
    _gone(*pids)


def test_interrupt_lets_the_child_clean_up_past_a_broad_handler() -> None:
    with _start("interruptible") as child:
        child.receive(timeout=30, max_body=1)
        time.sleep(0.2)
        child.interrupt()
        assert child.receive(timeout=30, max_body=1)[0] == {"cleaned": True}


def test_memory_in_use_is_measured() -> None:
    with _start("hungry") as child:
        before = child.memory_used_bytes()
        child.send({"bytes": 200 * 1024 * 1024})
        child.receive(timeout=60, max_body=1)
        assert child.memory_used_bytes() > before + 150 * 1024 * 1024


@pytest.mark.skipif(sys.platform != "linux", reason="a kernel limit on Linux only")
def test_the_memory_limit_is_enforced_by_the_kernel() -> None:
    with _start("hungry", memory_limit_bytes=300 * 1024 * 1024) as child:
        child.send({"bytes": 600 * 1024 * 1024})
        with pytest.raises(ChildClosed):
            child.receive(timeout=60, max_body=1)


def test_a_target_names_a_module_and_a_function() -> None:
    with pytest.raises(ValueError, match="module:function"):
        ChildProcess.start("nothing", env={})
