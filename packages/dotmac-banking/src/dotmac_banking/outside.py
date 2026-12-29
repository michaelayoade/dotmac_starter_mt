"""What banking asks of others, when somebody gives it: the bank's connections
and account names (the integrator), and the payment file (reporting). With no
giver nothing is offered and nothing is taken for checked.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import partner
from dotmac_kernel.exceptions import ConflictError
from sqlalchemy.orm import Session

#: ``connections(ctx)``, ``tie(ctx, record_id, values)``, ``untie(ctx, record_id)``,
#: ``check_of(db, ...)``, ``ask(db, ...)``.
OUTSIDE: Final = "banking.outside"
#: ``choices(ctx, record_id)``, ``take(ctx, record_id, values)``,
#: ``make(db, ...)``.
FILE_MAKER: Final = "banking.file_maker"


def connection_options(ctx: Any) -> list[tuple[str, str]]:
    found = partner(OUTSIDE)
    return [] if found is None else found.connections(ctx)


def tie_account(ctx: Any, record_id: str, values: Mapping[str, Any]) -> None:
    _outside().tie(ctx, record_id, values)


def untie_account(ctx: Any, record_id: str, values: Mapping[str, Any]) -> None:
    _outside().untie(ctx, record_id)


def check_of(
    db: Session,
    *,
    tenant_id: UUID,
    subject: tuple[str, str, str],
    number: str,
    bank_code: str,
) -> Any:
    """The last answer about this number's name, or None: not checked."""
    found = partner(OUTSIDE)
    if found is None:
        return None
    return found.check_of(
        db,
        tenant_id=tenant_id,
        subject=subject,
        number=number,
        bank_code=bank_code,
    )


def checker_connected(db: Session, tenant_id: UUID) -> bool:
    """Whether somebody is there to ask an account's name."""
    found = partner(OUTSIDE)
    return found is not None and found.connected(db, tenant_id)


def ask(db: Session, **asked: Any) -> None:
    _outside().ask(db, **asked)


def _outside() -> Any:
    found = partner(OUTSIDE)
    if found is None:
        raise ConflictError("No connection to a bank is set up here.", code="blocked")
    return found


def maker() -> Any:
    found = partner(FILE_MAKER)
    if found is None:
        raise ConflictError(
            "Payment files are made with reports, which are not on.", code="blocked"
        )
    return found


__all__ = [
    "FILE_MAKER",
    "OUTSIDE",
    "ask",
    "check_of",
    "checker_connected",
    "connection_options",
    "maker",
    "tie_account",
    "untie_account",
]
