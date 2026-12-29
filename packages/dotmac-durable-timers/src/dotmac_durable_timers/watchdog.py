"""Ends a child on time when the supervisor's one thread cannot.

The loop enforces limits itself, but it also talks to the database, and a
database that stops answering would stop the limits with it. This thread holds
each running child's deadline, the earlier of its hard limit and the last
renewal plus the abandon time, and kills the child's process group. It never
touches the database. The loop then sees the closed pipe and records why.
"""

from __future__ import annotations

import os
import signal
import threading
from collections.abc import Callable
from typing import Final, Protocol

#: The loop acts first when it can.
GRACE_SECONDS: Final[float] = 1.0
_EVERY: Final[float] = 0.2


class Watched(Protocol):
    began: float
    renewed: float
    reason: str | None


class Watchdog:
    def __init__(
        self, monotonic: Callable[[], float], *, hard: str, abandon: str
    ) -> None:
        self._now = monotonic
        self._hard = hard
        self._abandon = abandon
        self._lock = threading.Lock()
        self._watched: dict[int, tuple[Watched, float, float]] = {}
        self._thread: threading.Thread | None = None

    def watch(
        self, pid: int, run: Watched, *, hard_seconds: float, abandon_seconds: float
    ) -> None:
        # 0 and 1 are not a child's group.
        if pid <= 1:
            return
        with self._lock:
            self._watched[pid] = (run, hard_seconds, abandon_seconds)
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._loop, name="task-watchdog", daemon=True
                )
                self._thread.start()

    def forget(self, pid: int) -> None:
        """Before the child is reaped, so that its number is never reused."""
        with self._lock:
            self._watched.pop(pid, None)

    def _loop(self) -> None:
        idle = threading.Event()
        while not idle.wait(_EVERY):
            self._check()

    def _check(self) -> None:
        with self._lock:
            now = self._now() - GRACE_SECONDS
            for pid, (run, hard, abandon) in list(self._watched.items()):
                if now >= run.began + hard:
                    run.reason = run.reason or self._hard
                elif now >= run.renewed + abandon:
                    run.reason = self._abandon
                else:
                    continue
                del self._watched[pid]
                try:
                    os.killpg(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
