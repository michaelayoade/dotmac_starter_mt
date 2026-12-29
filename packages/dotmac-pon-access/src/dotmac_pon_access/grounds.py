"""What lets "Not coming back" close a device's serial number (D-1348).

It writes nothing off: the device went to cost when it was issued. Whoever may
hand devices over says it, and the stock step runs on this ground, only while
that device is pressed and only for the serial number stock found for it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from typing import Any
from uuid import UUID

from dotmac_kernel.commands import Ground
from dotmac_kernel.contributions import CommandGround
from dotmac_kernel.exceptions import ForbiddenError
from sqlalchemy import select

from dotmac_pon_access.models import Ont

_GROUND = "pon_access.not_coming_back"
#: The device pressed, its serial number as stock holds it, and the stock step.
_pressed: ContextVar[tuple[UUID, str, str] | None] = ContextVar(
    "pon_not_coming_back", default=None
)


def pressed(ont_id: UUID) -> Callable[[str, str], AbstractContextManager[Ground]]:
    """``(serial_number, command) -> the ground``, for the stock's owner."""

    @contextmanager
    def proof(serial_number: str, command: str) -> Iterator[Ground]:
        token = _pressed.set((ont_id, serial_number, command))
        try:
            yield Ground(_GROUND, ont_id)
        finally:
            _pressed.reset(token)

    return proof


def _covers(
    db: Any,
    *,
    tenant_id: UUID,
    run_id: UUID,
    command: str,
    subject_id: str,
    content_digest: str,
    refused: str,
    acted_by: UUID | None,
    act_key: str,
) -> None:
    if refused or _pressed.get() != (run_id, content_digest, command):
        raise ForbiddenError("You do not have the right to do this.")


def _hold_device(db: Any, tenant_id: UUID, run_id: UUID) -> object:
    return db.scalar(
        select(Ont.id)
        .where(Ont.tenant_id == tenant_id, Ont.id == run_id)
        .with_for_update()
    )


NOT_COMING_BACK = CommandGround(_GROUND, _covers, _hold_device)

__all__ = ["NOT_COMING_BACK", "pressed"]
