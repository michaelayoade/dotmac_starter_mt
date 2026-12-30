"""Writing lines without ever waiting on a reader that has stopped.

One thread writes. A caller waits for its own line, so a line is out when the log
call returns, but only briefly: if the output is not being read, callers stop
waiting, lines collect in a bounded queue, and what does not fit is dropped,
counted, reported in the output when it flows again, and shown in the metrics.
"""

from __future__ import annotations

import json
import os
import threading
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

#: The longest a log call waits for its line to be written.
WAIT_SECONDS = 0.05
#: The longest the process waits at exit for queued lines.
DRAIN_SECONDS = 1.0

dropped = 0
failed = 0
limit = 1000
#: Called once per lost line, for the metrics.
on_lost: Callable[[], None] | None = None


def _lost(*, full: bool) -> None:
    global dropped, failed
    if full:
        dropped += 1
    else:
        failed += 1
    if on_lost is not None:
        on_lost()


def _write(stream: Any, text: str) -> None:
    try:
        descriptor = stream.fileno()
    except (AttributeError, OSError, ValueError):
        stream.write(text)
        stream.flush()
        return
    # Straight to the descriptor: a blocked write then holds no lock that the
    # interpreter needs at exit.
    data = text.encode("utf-8", "replace")
    while data:
        data = data[os.write(descriptor, data) :]


class _Writer:
    def __init__(self) -> None:
        self.condition = threading.Condition()
        self.queue: deque[tuple[int, Any, str]] = deque()
        self.sent = 0
        self.done = 0
        self.stalled = False
        self.unreported = 0
        self.thread: threading.Thread | None = None

    def put(self, stream: Any, text: str) -> None:
        with self.condition:
            if len(self.queue) >= limit:
                self.unreported += 1
                _lost(full=True)
                return
            self.sent += 1
            ticket = self.sent
            self.queue.append((ticket, stream, text))
            if self.thread is None:
                self.thread = threading.Thread(
                    target=self._run, name="log-writer", daemon=True
                )
                self.thread.start()
            self.condition.notify_all()
            if not self.stalled and not self.condition.wait_for(
                lambda: self.done >= ticket, WAIT_SECONDS
            ):
                self.stalled = True

    def drain(self) -> None:
        with self.condition:
            if not self.stalled:
                self.condition.wait_for(lambda: self.done >= self.sent, DRAIN_SECONDS)

    def _run(self) -> None:
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.queue)
                ticket, stream, text = self.queue.popleft()
                missed, self.unreported = self.unreported, 0
            if missed:
                text = _report(missed) + text
            try:
                _write(stream, text)
            except Exception:
                _lost(full=False)
            with self.condition:
                self.done = ticket
                if not self.queue:
                    self.stalled = False
                self.condition.notify_all()


def _report(count: int) -> str:
    line = {
        "timestamp": datetime.now(UTC).isoformat(),
        "level": "WARNING",
        "logger": "dotmac.monitoring",
        "message": "log lines were dropped",
        "count": count,
    }
    return json.dumps(line) + "\n"


_writer = _Writer()


def write_line(stream: Any, text: str) -> None:
    _writer.put(stream, text + "\n")


def drain() -> None:
    _writer.drain()


def reset() -> None:
    """A fresh writer and zero counts: after a fork, and to undo the set-up."""
    global _writer, dropped, failed, on_lost
    _writer = _Writer()
    dropped = failed = 0
    on_lost = None


def _after_fork() -> None:
    # The thread is not in the child, and its lock may be held.
    global _writer
    _writer = _Writer()


os.register_at_fork(after_in_child=_after_fork)


__all__ = [
    "DRAIN_SECONDS",
    "WAIT_SECONDS",
    "drain",
    "reset",
    "write_line",
]
