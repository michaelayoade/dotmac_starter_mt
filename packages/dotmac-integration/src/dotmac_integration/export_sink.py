"""Where a connector hands an export, without knowing where it is kept.

It holds the content in memory for the caller that asked, inside
:func:`taking`; ``brought`` seals it. Outside it nobody asked, so it refuses.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from uuid import UUID, uuid4


@dataclass(slots=True)
class Taking:
    limit: int
    #: reference to (connection, content); never shown
    taken: dict[str, tuple[UUID, bytes]] = field(default_factory=dict, repr=False)
    too_big: bool = False


_TAKING: ContextVar[Taking | None] = ContextVar("brought_taking", default=None)


def sink(*, installation_id: UUID, content: bytes) -> str:
    """The connectors' ``ExportSink``. Outside :func:`taking` nobody asked, so
    it refuses."""
    box = _TAKING.get()
    if box is None:
        raise LookupError("nobody asked for this export")
    if len(content) > box.limit:
        box.too_big = True
        raise LookupError("too_big")
    reference = uuid4()
    box.taken[str(reference)] = (installation_id, content)
    return str(reference)


@contextmanager
def taking(limit: int) -> Iterator[Taking]:
    box = Taking(limit)
    token = _TAKING.set(box)
    try:
        yield box
    finally:
        _TAKING.reset(token)
        box.taken.clear()


__all__ = ["Taking", "sink", "taking"]
