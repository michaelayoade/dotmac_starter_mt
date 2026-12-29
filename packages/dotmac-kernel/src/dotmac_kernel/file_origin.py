"""Whether what is being saved comes from a loaded file.

A record from a file starts no automation and is not told to an outside address
by itself. The mark is set by the run that loads, never read from a text, and it
goes with what that run queues: the outbox row and the task run.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_MARK: ContextVar[bool] = ContextVar("dotmac.from_a_file", default=False)


def from_a_file() -> bool:
    return _MARK.get()


@contextmanager
def loading_a_file(said: bool = True) -> Iterator[None]:
    """Everything saved and queued inside is from a file. ``said`` false changes
    nothing, so that a kept mark can be passed on; only `planned_for_later`
    takes a mark off. Whoever writes flushes before leaving."""
    token = _MARK.set(said or _MARK.get())
    try:
        yield
    finally:
        _MARK.reset(token)


@contextmanager
def planned_for_later() -> Iterator[None]:
    """What a load plans for a moment still to come is ordinary work then. The
    caller flushes its own changes first: they are still the load's."""
    token = _MARK.set(False)
    try:
        yield
    finally:
        _MARK.reset(token)


__all__ = ["from_a_file", "loading_a_file", "planned_for_later"]
