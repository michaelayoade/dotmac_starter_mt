"""What the books say to purchasing's "received but not billed": what one
account holds, by the document that wrote it."""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.exceptions import ConflictError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_accounting.contracts import JournalStatus
from dotmac_accounting.ledger_settings import EXCHANGE_DIFFERENCE
from dotmac_accounting.models import (
    Account,
    AccountCategory,
    JournalEntry,
    JournalLine,
)
from dotmac_accounting.own_journals import named_account


def same_type(
    db: Session, tenant_id: UUID, accounts: Iterable[UUID], like: UUID
) -> set[UUID]:
    """Those of ``accounts`` whose type (asset, liability, expense ...) is that
    of ``like``."""
    found = dict(
        db.execute(
            select(Account.id, AccountCategory.account_class)
            .join(
                AccountCategory,
                (AccountCategory.tenant_id == Account.tenant_id)
                & (AccountCategory.id == Account.category_id),
            )
            .where(Account.tenant_id == tenant_id, Account.id.in_({*accounts, like}))
        ).all()
    )
    return {x for x in accounts if x == like or found.get(x) == found.get(like)}


class _Ledger:
    def same_type(
        self, db: Session, tenant_id: UUID, accounts: Iterable[UUID], like: UUID
    ) -> set[UUID]:
        return same_type(db, tenant_id, accounts, like)

    def exchange_account(self, db: Session, tenant_id: UUID) -> UUID:
        """Where what two rates make of one price goes; refused, in words, while
        the settings name none of this company."""
        try:
            return named_account(db, tenant_id, EXCHANGE_DIFFERENCE)
        except ValueError as exc:
            raise ConflictError(str(exc)) from exc

    def entries(
        self, db: Session, tenant_id: UUID, account: UUID
    ) -> list[tuple[str, str, Decimal]]:
        """Credit less debit. A reversed entry stays: its reversal stands
        against it."""
        return [
            (str(document), kind, Decimal(amount or 0))
            for document, kind, amount in db.execute(
                select(
                    JournalEntry.source_document_id,
                    JournalEntry.source_document_kind,
                    func.sum(
                        JournalLine.credit_functional - JournalLine.debit_functional
                    ),
                )
                .join(
                    JournalLine,
                    (JournalLine.tenant_id == JournalEntry.tenant_id)
                    & (JournalLine.journal_id == JournalEntry.id),
                )
                .where(
                    JournalEntry.tenant_id == tenant_id,
                    JournalEntry.status.in_(
                        (JournalStatus.POSTED, JournalStatus.REVERSED)
                    ),
                    JournalLine.account_id == account,
                )
                .group_by(
                    JournalEntry.source_document_id,
                    JournalEntry.source_document_kind,
                )
            )
        ]


CONTRIBUTION = Contribution(
    "procurement.receipt_booking", Partner("accounting", _Ledger(), part="the ledger")
)
