"""Hold the VAT of suppliers' bills until they are paid: the door.

A person names the account the VAT waits on and the account it goes to. From
then on the VAT of a bill booked on the first is held, and is claimed as the
bill is paid (`tax_release`). It can't be changed or taken back: it is stopped
by using another tax account, and old bills finish as they were. So an account
is taken only while nothing stands on it: VAT claimed already would otherwise
be claimed a second time.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.booking import (
    account_class,
    account_name,
    account_used,
    clearing_refusal,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_currency
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.money import currency
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import or_, select

from dotmac_payables import service
from dotmac_payables.contracts import (
    DeclareTaxDeferral,
    InvoiceStatus,
    PayablesError,
)
from dotmac_payables.models import (
    SupplierInvoice,
    SupplierInvoiceLine,
    TaxDeferralPolicy,
)
from dotmac_payables.records import SupplierBill, SupplierBillLine


def _words(key: str, text: str) -> LocalizedText:
    return LocalizedText(f"payables.hold_tax.{key}", text)


ASK: Final = (
    ActionField(
        "held",
        _words("held", "Account where the tax is held until the bill is paid"),
        kind="record",
        record="accounting.account",
        required=True,
        help=_words("held_help", "A new asset account: nothing on it yet."),
    ),
    ActionField(
        "claimed",
        _words("claimed", "Account it goes to when the bill is paid"),
        kind="record",
        record="accounting.account",
        required=True,
    ),
    ActionField(
        "why",
        _words("why", "Reason, or the paper that says so"),
        required=True,
        max_length=255,
    ),
    ActionField(
        "accountant",
        _words("accountant", "The accountant wants this tax held until paid"),
        kind="checkbox",
        required=True,
        help=_words(
            "confirm",
            "VAT of bills booked on this account from now on is claimed when they "
            "are paid. This can't be changed, only stopped by using another tax "
            "account.",
        ),
    ),
)
_NEW_ACCOUNT: Final = "Choose a new account for this"


def _refuse(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


def _existing(ctx: ListContext, ref: str) -> UUID:
    """An account of the books that is no money account."""
    try:
        account_id = UUID(ref)
    except ValueError:
        raise _refuse("Choose an account.") from None
    found = account_class(ctx.db, ctx.tenant_id, account_id)
    if not found:
        raise _refuse(
            "Accounting can't say what this account is, so tax can't be held here."
        )
    if why := clearing_refusal(ctx.db, ctx.tenant_id, ref):
        raise _refuse(f"{_NEW_ACCOUNT}: this one {why}.")
    return account_id


def _handed_in(ctx: ListContext, ref: str) -> bool:
    """A bill on its way into the books names the account."""
    form = select(SupplierBillLine.id).join(
        SupplierBill,
        (SupplierBill.tenant_id == SupplierBillLine.tenant_id)
        & (SupplierBill.id == SupplierBillLine.bill),
    )
    invoice = select(SupplierInvoiceLine.id).join(
        SupplierInvoice,
        (SupplierInvoice.tenant_id == SupplierInvoiceLine.tenant_id)
        & (SupplierInvoice.id == SupplierInvoiceLine.invoice_id),
    )
    return any(
        ctx.db.scalar(statement.limit(1)) is not None
        for statement in (
            form.where(
                SupplierBill.tenant_id == ctx.tenant_id,
                SupplierBill.status == "waiting",
                or_(
                    SupplierBillLine.tax_account == ref,
                    SupplierBillLine.expense_account == ref,
                ),
            ),
            invoice.where(
                SupplierInvoice.tenant_id == ctx.tenant_id,
                SupplierInvoice.status.in_(
                    (InvoiceStatus.DRAFT, InvoiceStatus.SUBMITTED)
                ),
                or_(
                    SupplierInvoiceLine.tax_account_ref == ref,
                    SupplierInvoiceLine.posting_account_ref == ref,
                ),
            ),
        )
    )


def hold(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    held = str(values.get("held") or "").strip().lower()
    claimed = str(values.get("claimed") or "").strip().lower()
    why = str(values.get("why") or "").strip()
    if not why:
        raise _refuse("Say why, or name the paper.")
    account_id = _existing(ctx, held)
    claimed_id = _existing(ctx, claimed)
    # the choice is for good: never an income or a cost account
    if account_class(ctx.db, ctx.tenant_id, claimed_id) not in ("ASSET", "LIABILITY"):
        raise _refuse(
            "The account it goes to when the bill is paid is an asset or a "
            "liability account."
        )
    if account_class(ctx.db, ctx.tenant_id, account_id) != "ASSET":
        raise _refuse(f"{_NEW_ACCOUNT}: an asset account.")
    if account_used(ctx.db, ctx.tenant_id, held) is not False:
        raise _refuse(f"{_NEW_ACCOUNT}: this one already has entries in the books.")
    if _handed_in(ctx, held):
        raise _refuse(f"{_NEW_ACCOUNT}: a bill handed in already names this one.")
    money = currency(company_currency(ctx.db, ctx.tenant_id))
    try:
        policy = service.declare_tax_deferral(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=DeclareTaxDeferral(
                held, claimed, money.minor_units, str(ctx.actor_id), why
            ),
            idempotency_key=f"hold_tax:{record_id}",
            idempotency_expires_at=None,
            declared_at=ctx.now,
        )
    except PayablesError as refused:
        said = str(refused)
        if said.startswith("fault: "):
            raise
        raise _refuse(said.removesuffix(f" ({refused.code})")) from refused
    return policy.id


def _rows(db: Any, scope: Any, ids: Any) -> list[TaxDeferralPolicy]:
    return list(
        db.scalars(
            select(TaxDeferralPolicy).where(
                TaxDeferralPolicy.tenant_id == scope.tenant_id,
                TaxDeferralPolicy.id.in_(list(ids)),
            )
        )
    )


def held_on(db: Any, scope: Any, ids: Any, viewer: Any) -> Mapping[UUID, str]:
    return {
        x.id: account_name(db, scope.tenant_id, x.deferral_account_ref)
        or x.deferral_account_ref
        for x in _rows(db, scope, ids)
    }


def goes_to(db: Any, scope: Any, ids: Any, viewer: Any) -> Mapping[UUID, str]:
    return {
        x.id: account_name(db, scope.tenant_id, x.release_account_ref)
        or x.release_account_ref
        for x in _rows(db, scope, ids)
    }


def set_by(db: Any, scope: Any, ids: Any, viewer: Any) -> Mapping[UUID, str]:
    rows = _rows(db, scope, ids)
    names: dict[str, str] = {}
    for x in rows:
        try:
            person = db.get(Party, UUID(x.declared_by))
        except ValueError:
            person = None
        if person is not None and person.tenant_id == scope.tenant_id:
            names[x.declared_by] = person.display_name
    return {x.id: names.get(x.declared_by, x.declared_by) for x in rows}


__all__ = ["ASK", "goes_to", "held_on", "hold", "set_by"]
