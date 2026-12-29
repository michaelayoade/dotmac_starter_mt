"""What these books still need before another application's daily totals can be
booked, listed with the money checks while a connection carries them: the roles
without an account until the first total is booked, and the VAT of totals that no
tax register takes. It informs; nothing is stopped or repaired by it."""

from __future__ import annotations

from decimal import Decimal
from typing import Final
from uuid import UUID

from dotmac_kernel.money_checks import MoneyCheck, MoneyRow
from dotmac_posting_contracts import CATALOGUES
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting import total_vat
from dotmac_accounting.models import SCHEMA, JournalEntry, ReceivedTotal
from dotmac_accounting.posting_catalogue import RoleCatalogue
from dotmac_accounting.roles import roles_never_set


def _first_total(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    if not any(asked(db, tenant_id) for asked in total_vat.RUNNING):
        return ()
    return (*_accounts(db, tenant_id), *_no_tax(db, tenant_id))


def _accounts(db: Session, tenant_id: UUID) -> list[MoneyRow]:
    entry = JournalEntry
    booked = db.scalar(
        select(entry.id)
        .where(
            entry.tenant_id == tenant_id, entry.source_document_kind == "daily_total"
        )
        .limit(1)
    )
    if booked is not None:
        return []
    return [
        MoneyRow(f"no account is set for {use}", None, None)
        for data in CATALOGUES.values()
        for use in roles_never_set(db, tenant_id, RoleCatalogue.from_data(data()))
    ]


def _no_tax(db: Session, tenant_id: UUID) -> list[MoneyRow]:
    """VAT that waits for Tax. It keeps its figures, so nothing is lost: once Tax is
    here the job puts each total's in the register, one time."""
    if total_vat.tax_register() is not None:
        return []
    row = ReceivedTotal
    waiting: dict[str, list[ReceivedTotal]] = {}
    for one in db.scalars(
        select(row)
        .where(
            row.tenant_id == tenant_id,
            row.vat_placed.is_(False),
            row.counts.is_not(False),
        )
        .order_by(row.day, row.number)
    ):
        if one.figures:
            waiting.setdefault(one.currency, []).append(one)
    return [
        MoneyRow(
            f"{len(rows)} {currency} daily total(s) carry VAT and Tax is not installed "
            "here, or is switched off: their VAT is in no register",
            min(one.received_at for one in rows),
            sum((total_vat.vat_of(one) for one in rows), Decimal(0)),
        )
        for currency, rows in sorted(waiting.items())
    ]


CHECK: Final = MoneyCheck(
    "ledger.first_total",
    12,
    "accounting",
    "accounting.journal.post",
    "Set each account on its page, Use for; roles this company never uses may stay "
    "without one. Install Tax: the VAT that waits is then put in the register by "
    "itself, once.",
    rows=_first_total,
    informs=True,
    tables=(f"{SCHEMA}.journal_entries", f"{SCHEMA}.received_totals"),
)

__all__ = ["CHECK"]
