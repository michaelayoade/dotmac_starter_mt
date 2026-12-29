"""What lets a delivery or a return move its own goods (D-1338).

Accepting, reversing and sending back ask the document's right. The stock
movement they make asks none of Stock's: it runs on this ground, which holds
only while that document is pressed, only for its own cause and only for the
step the press needs. No page, request or other code can say so.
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

from dotmac_procurement.models import GoodsReceipt, SupplierReturn

_GROUND = "procurement.document"
#: The document pressed, its cause and the stock steps it needs.
_pressed: ContextVar[tuple[UUID, str, frozenset[str]] | None] = ContextVar(
    "procurement_stock_press", default=None
)


@contextmanager
def pressed(
    document_id: UUID, cause_kind: str, commands: frozenset[str]
) -> Iterator[Ground]:
    token = _pressed.set((document_id, f"{cause_kind}:{document_id}", commands))
    try:
        yield Ground(_GROUND, document_id)
    finally:
        _pressed.reset(token)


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
    for model in (GoodsReceipt, SupplierReturn):
        found = db.scalar(
            select(model.id)
            .where(model.tenant_id == tenant_id, model.id == run_id)
            .with_for_update()
        )
        if found is not None:
            return found
    return None


DOCUMENT_GROUND = CommandGround(_GROUND, _covers, _hold_document)

__all__ = ["DOCUMENT_GROUND", "pressed"]
