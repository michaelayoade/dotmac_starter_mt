"""The watchdog ends a process group on time with no help from anyone."""

import subprocess
import sys
import time
from dataclasses import dataclass

from dotmac_durable_timers import watchdog


@dataclass
class _Run:
    began: float
    renewed: float
    reason: str | None = None


def _sleeper() -> "subprocess.Popen[bytes]":
    return subprocess.Popen(  # noqa: S603 - fixed program
        [sys.executable, "-c", "import time; time.sleep(60)"],
        start_new_session=True,
    )


def _watched(
    monkeypatch, hard: float, abandon: float, *, renewed_ago: float = 0.0
) -> tuple[_Run, int]:
    monkeypatch.setattr(watchdog, "GRACE_SECONDS", 0.0)
    dog = watchdog.Watchdog(time.monotonic, hard="hard", abandon="abandon")
    child = _sleeper()
    now = time.monotonic()
    run = _Run(began=now, renewed=now - renewed_ago)
    dog.watch(child.pid, run, hard_seconds=hard, abandon_seconds=abandon)
    try:
        return run, child.wait(timeout=5)
    finally:
        child.kill()


def test_a_child_past_its_hard_limit_is_killed(monkeypatch) -> None:
    run, status = _watched(monkeypatch, 0.3, 60)
    assert (run.reason, status) == ("hard", -9)


def test_a_child_with_no_renewal_is_killed(monkeypatch) -> None:
    run, status = _watched(monkeypatch, 60, 1, renewed_ago=0.7)
    assert (run.reason, status) == ("abandon", -9)


def test_a_group_that_is_not_a_childs_is_never_watched() -> None:
    dog = watchdog.Watchdog(time.monotonic, hard="hard", abandon="abandon")
    dog.watch(0, _Run(0.0, 0.0), hard_seconds=0, abandon_seconds=0)
    assert not dog._watched
