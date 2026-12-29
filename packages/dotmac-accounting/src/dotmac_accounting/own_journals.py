"""Journals the ledger makes for itself: openings, year ends, currency."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.fingerprints import fingerprint_of
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import SettingSpec, resolve_strict
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting import service
from dotmac_accounting.contracts import (
    CreateJournal,
    JournalKind,
    JournalLineInput,
    JournalStatus,
    PeriodStatus,
    ReverseJournal,
    SourceIdentity,
)
from dotmac_accounting.models import Account, JournalEntry
from dotmac_accounting.posting_keys import idempotency_key, journal_number

OWNER = "accounting"
PREFIX = "GL-"

#: (account, debit, credit)
Row = tuple[UUID, Decimal, Decimal]


def setting(db: Session, tenant_id: UUID, spec: SettingSpec) -> object:
    return resolve_strict(db, spec, scope=SettingScope.tenant(tenant_id))


def named_account(db: Session, tenant_id: UUID, spec: SettingSpec[str]) -> UUID:
    """The account a setting names; refused while it names none of this company."""
    said = str(setting(db, tenant_id, spec) or "")
    try:
        found = db.scalar(
            select(Account.id).where(
                Account.tenant_id == tenant_id, Account.id == UUID(said)
            )
        )
    except ValueError:
        found = None
    if found is None:
        raise ValueError(f"Choose the {spec.label.lower()} in the settings.")
    return found


def signed(account_id: UUID, amount: Decimal) -> Row:
    """A debit for an amount above nought, a credit below."""
    return (account_id, max(amount, Decimal(0)), max(-amount, Decimal(0)))


def write(
    db: Session,
    tenant_id: UUID,
    *,
    document_kind: str,
    document_id: UUID,
    version: str,
    kind: JournalKind,
    day: date,
    currency: str,
    rate: Decimal,
    rows: Sequence[Row],
    description: str,
    actor_id: str,
    now: datetime,
) -> str:
    """One posted journal. A reopened month takes it: these are its corrections."""
    source = SourceIdentity(
        OWNER,
        document_kind,
        str(document_id),
        version,
        fingerprint_of(
            {
                "day": day.isoformat(),
                "rows": [[str(a), str(d), str(c)] for a, d, c in rows],
            }
        ),
    )
    scope = TenantScope(tenant_id)
    month = service._period_for_date(db, tenant_id, day)
    token = month.reopen_token if month.status is PeriodStatus.REOPENED else None
    journal = service.create_journal(
        db,
        scope=scope,
        command=CreateJournal(
            number=journal_number(PREFIX, source),
            kind=kind,
            entry_date=day,
            posting_date=day,
            currency_code=currency,
            exchange_rate=rate,
            description=description,
            reference=f"{document_kind}:{document_id}",
            source=source,
            lines=tuple(
                JournalLineInput(account_id=a, debit=d, credit=c) for a, d, c in rows
            ),
        ),
        idempotency_key=idempotency_key(source, "create"),
        idempotency_expires_at=None,
        recorded_at=now,
    )
    service.post_journal(
        db,
        scope=scope,
        journal_id=journal.id,
        approval_reference=f"command:{OWNER}:{document_kind}",
        posted_by=actor_id,
        reopen_token=token,
        idempotency_key=idempotency_key(source, "post"),
        idempotency_expires_at=None,
        posted_at=now,
    )
    return journal.number


def take_back(
    db: Session,
    tenant_id: UUID,
    *,
    document_kind: str,
    document_id: UUID,
    day: date | None,
    reason: str,
    actor_id: str,
    now: datetime,
) -> None:
    """The exact opposite of every journal of the document, dated ``day`` or
    each on its own posting date."""
    found = db.scalars(
        select(JournalEntry).where(
            JournalEntry.tenant_id == tenant_id,
            JournalEntry.source_owner == OWNER,
            JournalEntry.source_document_kind == document_kind,
            JournalEntry.source_document_id == str(document_id),
            JournalEntry.status == JournalStatus.POSTED,
            JournalEntry.kind != JournalKind.REVERSAL,
        )
    ).all()
    for original in found:
        on = day or original.posting_date
        month = service._period_for_date(db, tenant_id, on)
        service.reverse_journal(
            db,
            scope=TenantScope(tenant_id),
            command=ReverseJournal(
                journal_id=original.id,
                number=f"R-{original.number}"[:50],
                posting_date=on,
                reason=reason,
                approval_reference=f"command:{OWNER}:{document_kind}",
                reversed_by=actor_id,
                reopen_token=month.reopen_token
                if month.status is PeriodStatus.REOPENED
                else None,
            ),
            idempotency_key=f"reverse:{original.id}",
            idempotency_expires_at=None,
            reversed_at=now,
            from_document=True,
        )


__all__ = [
    "OWNER",
    "Row",
    "named_account",
    "setting",
    "signed",
    "take_back",
    "write",
]
