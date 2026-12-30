"""Whether a billing paper is still needed, and whom it is about: what the
register of issued papers asks before one is released. The `Keeping` entries
and whom a paper is about are declared in ``papers.py``, the part that needs
the register and the customers.

An invoice or credit note is needed while it is a draft or anything is open on
it or on the invoice it credits; a receipt and an account's paper while the
account owes anything or holds money not yet used. One that isn't found is
needed."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.keeping_times import keeping_setting
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import register_specs
from sqlalchemy import Uuid, bindparam, select, text
from sqlalchemy.orm import Session

from dotmac_billing import models
from dotmac_billing.by_hand import unused_money
from dotmac_billing.open_amount import open_amount

_DOMAIN: Final = SettingDomain("billing")
_FROM: Final = "Months from the day it was issued; 0 keeps it always."
KEEP_INVOICES_MONTHS: Final = keeping_setting(
    _DOMAIN, "keep_invoices_months", "Invoices and credit notes paid in full", _FROM
)
KEEP_RECEIPTS_MONTHS: Final = keeping_setting(
    _DOMAIN, "keep_receipts_months", "Receipts of settled accounts", _FROM
)
KEEP_ACCOUNT_PAPERS_MONTHS: Final = keeping_setting(
    _DOMAIN, "keep_account_papers_months", "Papers of settled accounts", _FROM
)
register_specs([KEEP_INVOICES_MONTHS, KEEP_RECEIPTS_MONTHS, KEEP_ACCOUNT_PAPERS_MONTHS])

_SETTLED_DOCUMENTS: Final = text(
    f"SELECT d.id FROM {models.SCHEMA}.documents d"  # noqa: S608 - own schema and literals; values are bound
    " WHERE d.tenant_id = :tenant_id AND d.id IN :ids AND d.lifecycle = 'issued'"
    f" AND NOT ({open_amount()} > 0)"
    f" AND NOT EXISTS (SELECT 1 FROM {models.SCHEMA}.documents i"
    " WHERE i.tenant_id = d.tenant_id AND i.id = d.credits_document_id"
    f" AND {open_amount(row='i')} > 0)"
).bindparams(
    bindparam("tenant_id", type_=Uuid()),
    bindparam("ids", type_=Uuid(), expanding=True),
)
_OWES: Final = text(
    f"SELECT 1 FROM {models.SCHEMA}.documents d"  # noqa: S608 - own schema and literals; values are bound
    " WHERE d.tenant_id = :tenant_id AND d.billing_account_id = :account"
    " AND (d.lifecycle = 'draft'"
    f" OR (d.document_kind = 'invoice' AND {open_amount()} > 0)) LIMIT 1"
).bindparams(bindparam("tenant_id", type_=Uuid()), bindparam("account", type_=Uuid()))


def documents_needed(db: Session, tenant_id: UUID, ids: Sequence[UUID]) -> set[UUID]:
    if not ids:
        return set()
    settled = db.execute(
        _SETTLED_DOCUMENTS, {"tenant_id": tenant_id, "ids": list(ids)}
    ).scalars()
    return set(ids) - {UUID(str(found)) for found in settled}


def _settled_account(db: Session, tenant_id: UUID, account_id: UUID) -> bool:
    account = db.scalar(
        select(models.BillingAccount).where(
            models.BillingAccount.tenant_id == tenant_id,
            models.BillingAccount.id == account_id,
        )
    )
    if account is None:
        return False
    owes = db.execute(_OWES, {"tenant_id": tenant_id, "account": account_id}).first()
    return owes is None and unused_money(db, TenantScope(tenant_id), account) <= 0


def accounts_of(
    db: Session, tenant_id: UUID, model: Any, ids: Sequence[UUID]
) -> dict[UUID, UUID]:
    """Record id to its billing account."""
    column = model.id if model is models.BillingAccount else model.billing_account_id
    rows = db.execute(
        select(model.id, column).where(model.tenant_id == tenant_id, model.id.in_(ids))
    )
    return dict(rows.tuples().all())


def needed_by_account(model: Any) -> Any:
    def needed(db: Session, tenant_id: UUID, ids: Sequence[UUID]) -> set[UUID]:
        accounts = accounts_of(db, tenant_id, model, ids)
        settled = {
            account
            for account in set(accounts.values())
            if _settled_account(db, tenant_id, account)
        }
        return {one for one in ids if accounts.get(one) not in settled}

    return needed


__all__ = [
    "KEEP_ACCOUNT_PAPERS_MONTHS",
    "KEEP_INVOICES_MONTHS",
    "KEEP_RECEIPTS_MONTHS",
    "accounts_of",
    "documents_needed",
    "needed_by_account",
]
