"""While an action is being previewed, nothing may leave the database.

A preview is the command itself in a savepoint that is rolled back, so whatever
is only a row vanishes with it. Every writer that reaches outside (file
storage, a connector) says so here first and is refused.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_HELD: ContextVar[list[str] | None] = ContextVar("dotmac_preview_held", default=None)


class OutsideWrite(RuntimeError):
    """Something tried to leave the database while nothing may."""


@contextmanager
def nothing_leaves() -> Iterator[list[str]]:
    """Yields what tried to leave: a caller that swallowed the refusal (a
    follow-up does) is still known of."""
    tried: list[str] = []
    token = _HELD.set(tried)
    try:
        yield tried
    finally:
        _HELD.reset(token)


def refuse_outside(what: str) -> None:
    """Called by a writer that reaches outside the database, before it does."""
    tried = _HELD.get()
    if tried is not None:
        tried.append(what)
        raise OutsideWrite(f"{what}: not while an action is previewed")
