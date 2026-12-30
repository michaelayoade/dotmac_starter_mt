"""What lets a bill or a price credit move what stock is worth (D-1338).

Booking, voting and reversing ask the document's right. The price movement they
make asks none of Stock's: it runs on this ground, which holds only while that
document is pressed, only for its own cause and only for the steps the press
needs. No page, request or other code can say so.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from uuid import UUID

from dotmac_kernel.commands import Ground
from dotmac_kernel.contributions import CommandGround
from dotmac_kernel.exceptions import ForbiddenError
from sqlalchemy import select

from dotmac_payables.models import SupplierBill, SupplierCredit

_GROUND = "payables.document"
#: What the stock module names a price movement's cause; its id is the credit's,
#: or for a bill its invoice's.
_CAUSE = "bill_price"
#: The document pressed, the cause and the stock steps it needs.
_pressed: ContextVar[tuple[UUID, str, frozenset[str]] | None] = ContextVar(
    "payables_stock_press", default=None
)


@contextmanager
def pressed(
    document_id: UUID, cause_id: UUID, commands: frozenset[str]
) -> Iterator[None]:
    token = _pressed.set((document_id, f"{_CAUSE}:{cause_id}", commands))
    try:
        yield
    finally:
        _pressed.reset(token)


def current() -> Ground | None:
    """The ground of the document being pressed; None: none, and the stock
    module asks its own right."""
    said = _pressed.get()
    return None if said is None else Ground(_GROUND, said[0])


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
    said = _pressed.get()
    if (
        said is None
        or refused
        or (run_id, content_digest) != said[:2]
        or command not in said[2]
    ):
        raise ForbiddenError("You do not have the right to do this.")


def _hold_document(db: Any, tenant_id: UUID, run_id: UUID) -> object:
    for model in (SupplierCredit, SupplierBill):
        found = db.scalar(
            select(model.id)
            .where(model.tenant_id == tenant_id, model.id == run_id)
            .with_for_update()
        )
        if found is not None:
            return found
    return None


DOCUMENT_GROUND = CommandGround(_GROUND, _covers, _hold_document)

__all__ = ["DOCUMENT_GROUND", "current", "pressed"]
