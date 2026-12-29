"""Whether this code runs as a task of the app's runner.

An organisation's outside calls are made by tasks only, never while a web
request is being answered. The platform's side is the assembly's and is left to
it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

from dotmac_integration.planes import PLATFORM

_INSIDE: ContextVar[bool] = ContextVar("integration_inside_task", default=False)


class OutsideTask(RuntimeError):
    """An organisation's outside call was asked for outside a task."""


@contextmanager
def running_in_task() -> Iterator[None]:
    token = _INSIDE.set(True)
    try:
        yield
    finally:
        _INSIDE.reset(token)


def require_task(tenant_id: UUID) -> None:
    if tenant_id != PLATFORM and not _INSIDE.get():
        raise OutsideTask(
            "an organisation's outside call is made by a task, not from here"
        )
