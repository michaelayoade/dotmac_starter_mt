"""The fee for moving a service: a setting, none at the start. It is kept on the
request when the change is agreed and asked, once, as an ordinary one-time
charge when the move is carried out. Asking for it is ``charged``'s: an
application without charging has no fee."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID

from dotmac_kernel.money import DEFAULT_ROUNDING, currency
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy.orm import Session

from dotmac_service_changes.models import ServiceChangeRequest
from dotmac_service_changes.settings import (
    MOVE_CURRENCY,
    MOVE_FEE,
    MOVE_INCLUDES_TAX,
    MOVE_TAX,
)


class FeeNotSet(ValueError):
    """The fee setting holds something that is not an amount with a currency."""


@dataclass(frozen=True, slots=True)
class Payer:
    billing_account_id: UUID
    currency: str


@dataclass(frozen=True, slots=True)
class Fee:
    amount: Decimal
    currency: str
    tax_category: str
    includes_tax: bool


#: ``(db, tenant_id, service_id) -> Payer | None``; the application binds it.
PayerOf = Callable[[Session, UUID, UUID], "Payer | None"]
_PAYER: list[PayerOf] = []


def bind_payer(port: PayerOf | None) -> None:
    _PAYER[:] = [] if port is None else [port]


def payer_of(db: Session, tenant_id: UUID, service_id: UUID) -> Payer | None:
    return _PAYER[0](db, tenant_id, service_id) if _PAYER else None


#: ``(db, request, actor_ref=..., now=...)``; bound by ``charged``.
Asker = Callable[..., None]
_ASKER: list[Asker] = []


def bind_asker(port: Asker | None) -> None:
    _ASKER[:] = [] if port is None else [port]


def can_ask() -> bool:
    """Whether an agreed fee can be charged here."""
    return bool(_ASKER)


def ask_fee(
    db: Session, row: ServiceChangeRequest, *, actor_ref: str, now: datetime
) -> None:
    if not row.move_fee:
        return
    if not _ASKER:  # agreed while charging was there: not dropped in silence
        raise FeeNotSet("nothing here can charge the agreed move fee")
    _ASKER[0](db, row, actor_ref=actor_ref, now=now)


def move_fee(db: Session, tenant_id: UUID) -> Fee | None:
    """The fee as set, or None where there is none. Something unreadable is
    refused: a move is not given away by a typing mistake."""

    def said(spec: object) -> str:
        domain, key = spec.domain, spec.key  # type: ignore[attr-defined]
        return str(resolve_value(db, domain, key, tenant_id=tenant_id) or "").strip()

    amount = said(MOVE_FEE)
    if not amount:
        return None
    code = said(MOVE_CURRENCY).upper()
    try:
        value = Decimal(amount)
        currency(code)
    except (InvalidOperation, ValueError):
        raise FeeNotSet("the move fee is not set up") from None
    if not value.is_finite() or value < 0:
        raise FeeNotSet("the move fee is not set up")
    if value == 0:
        return None
    if not _ASKER:  # a move is not given away where nobody can ask
        raise FeeNotSet("a move fee is set, and nothing here can charge it")
    tax = said(MOVE_TAX)
    if not tax:
        raise FeeNotSet("the move fee has no tax category")
    includes = resolve_value(
        db, MOVE_INCLUDES_TAX.domain, MOVE_INCLUDES_TAX.key, tenant_id=tenant_id
    )
    return Fee(
        value.quantize(Decimal("0.01"), rounding=DEFAULT_ROUNDING),
        code,
        tax,
        bool(includes),
    )


__all__ = [
    "Fee",
    "FeeNotSet",
    "Payer",
    "ask_fee",
    "bind_asker",
    "bind_payer",
    "can_ask",
    "move_fee",
    "payer_of",
]
