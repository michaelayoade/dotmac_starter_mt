"""Payments received, loaded from a file: the link of billing with imports and
customers. It runs exactly when all run; a receipt is recorded by hand without
it.

One row, one payment, put on the customer's account unused by billing's own
command, so it is booked, checked against the same money typed or reported
elsewhere, and counted once by its reference. Putting it on invoices is the
same separate step as for any unused money.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_customers import get_account
from dotmac_imports import (
    KINDS_POINT,
    FieldSet,
    FieldSpec,
    ImportIssue,
    ImportKind,
    ImportRecord,
    KindContext,
    RowRejected,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import BadRequestError, DomainError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import Money, currency, exact_amount
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import select

from dotmac_billing import models, payment_banks
from dotmac_billing.contracts import AcceptSettlementV2, SettlementFundingLane
from dotmac_billing.errors import BillingError, BillingRuleViolation
from dotmac_billing.money_commands import BillingPorts, billing_commands
from dotmac_billing.named_invoice import NO_SUCH_INVOICE, put_on_invoice
from dotmac_billing.paid_twice import (
    lock_stripe,
    reference_in_words,
    reference_stripe,
)

__all__ = ["PAYMENT_KIND", "module"]

_SOURCE: Final = "import"
_EVIDENCE: Final = "imported_file"


def _given(record: ImportRecord, name: str) -> str:
    return str(record.first.get(name, "") or "").strip()


def _accounts(context: KindContext, record: ImportRecord) -> Sequence[Any]:
    """The billing accounts the row's customer number names."""
    account = models.BillingAccount
    number = _given(record, "account_number")
    customer = number and get_account(
        context.db,
        scope=TenantScope(context.tenant_id),
        account_number=number,
        required=False,
    )
    if not customer:
        return []
    statement = select(account.id, account.currency).where(
        account.tenant_id == context.tenant_id,
        account.customer_id == customer.id,
    )
    if said := _given(record, "currency"):
        statement = statement.where(account.currency == said.upper())
    return context.db.execute(statement).all()


def _amount(record: ImportRecord, code: str) -> Money:
    """What the row says, or refused: an amount is never rounded (D-2480)."""
    unit = currency(code)
    return Money.of(exact_amount(_given(record, "amount"), unit), unit)


def _bank(context: KindContext, record: ImportRecord, code: str) -> str:
    """The row's bank account, of the account's currency; "" for "not known"."""
    return payment_banks.said_bank(
        context.db, context.tenant_id, code, _given(record, "paid_into")
    )


def _check(context: KindContext, record: ImportRecord) -> Sequence[ImportIssue]:
    issues = []
    found = _accounts(context, record)
    if len(found) != 1:
        issues.append(
            ImportIssue(
                "account",
                "No account with this customer number"
                if not found
                else "This customer has more than one account: give the currency",
            )
        )
    if len(found) == 1:
        try:
            _bank(context, record, found[0][1])
        except BillingRuleViolation as error:
            issues.append(ImportIssue("paid_into", error.message))
        try:
            _amount(record, found[0][1])
        except BadRequestError as error:
            issues.append(ImportIssue("amount", str(error)))
    if Decimal(_given(record, "amount")) <= 0:
        issues.append(ImportIssue("amount", "The amount must be above nought"))
    if date.fromisoformat(_given(record, "date")) > company_day(
        context.db, context.tenant_id, datetime.now(UTC)
    ):
        issues.append(ImportIssue("date", "The payment's day is still to come"))
    return issues


def _identity(record: ImportRecord) -> str | None:
    reference = _given(record, "reference")
    return f"payment:{reference}" if reference else None


def _exists(context: KindContext, record: ImportRecord) -> bool:
    payment = models.ConfirmedSettlement
    return (
        context.db.scalar(
            select(payment.id)
            .where(
                payment.tenant_id == context.tenant_id,
                payment.source_system == _SOURCE,
                payment.source_settlement_key == _given(record, "reference"),
            )
            .limit(1)
        )
        is not None
    )


def _turns(context: KindContext, records: Sequence[ImportRecord]) -> Sequence[str]:
    """What the file's rows will hold, taken in one order before the first row:
    the accounts, then the banks, then the references, as a payment by hand
    takes them. Two files over the same ones in another order wait, and neither
    ends (D-1083)."""
    accounts = {str(a.id) for r in records for a in _accounts(context, r)}
    banks = {_given(r, "paid_into") for r in records}
    banks = {b for b in banks if b and b.lower() != payment_banks.NOT_KNOWN}
    references = {_given(r, "reference") for r in records}
    stripes = {reference_stripe(r) for r in references if r}
    return [
        *(f"1:{a}" for a in accounts),
        *(f"2:{b}" for b in banks),
        *(f"3:{s:02d}" for s in stripes),
    ]


def _take_turn(context: KindContext, name: str) -> None:
    what, said = name[0], name[2:]
    if what == "2":
        payment_banks.lock_bank(context.db, context.tenant_id, said)
        return
    if what == "3":
        lock_stripe(context.db, context.tenant_id, int(said))
        return
    account = models.BillingAccount
    context.db.execute(
        select(account.id)
        .where(account.tenant_id == context.tenant_id, account.id == UUID(said))
        .with_for_update()
    )


def _write(context: KindContext, record: ImportRecord) -> dict[str, object]:
    party = context.db.get(Party, context.actor_id)
    found = _accounts(context, record)
    if party is None or len(found) != 1:
        raise RowRejected("not_available", "Not available")
    account_id, code = found[0]
    reference = _given(record, "reference")
    at = datetime.combine(date.fromisoformat(_given(record, "date")), time(12), UTC)
    ctx = ListContext(
        context.db,
        context.tenant_id,
        party,
        str(party.id),
        datetime.now(UTC),
        audience=STAFF,
    )
    ports = BillingPorts(confirmation_evidence=frozenset({_EVIDENCE}))
    command = billing_commands(ports)["billing.payment.receive"]
    scope = TenantScope(context.tenant_id)
    try:
        amount = _amount(record, code)
        bank = _bank(context, record, code)
        run_command(
            ctx,
            command,
            AcceptSettlementV2(
                scope=scope,
                billing_account_id=UUID(str(account_id)),
                source_system=_SOURCE,
                source_settlement_key=reference,
                source_version="1",
                amount=amount,
                occurred_at=at,
                observed_at=at,
                confirmation_evidence=_EVIDENCE,
                funding_lane=SettlementFundingLane.AVAILABLE_CREDIT,
                another_payment=_given(record, "another_payment"),
                other_money=_given(record, "other_money"),
                why_after_bounce=_given(record, "why_after_bounce"),
                paid_by=_given(record, "paid_by").lower(),
                paid_by_name=_given(record, "paid_by_name"),
                cash_destination_ref=bank or None,
            ),
            Key("form", f"import:{context.run_id}:{reference}"),
        )
        if number := _given(record, "invoice_number"):
            put = put_on_invoice(
                ctx,
                billing_commands(ports)["billing.payment.spread"],
                account_id=UUID(str(account_id)),
                number=number,
                amount=amount,
                paid_at=at,
                source_ref=f"billing.named:{account_id}:{reference}",
            )
            if put is None:
                raise RowRejected("refused", NO_SUCH_INVOICE)
    except BillingError as error:
        said = error.message
        if error.code == "billing.reference_in":
            # the row's refusal is kept: it names no customer
            said = reference_in_words(
                context.db, context.tenant_id, error.details["other"], None
            )
        raise RowRejected("refused", said) from None
    except DomainError as error:
        raise RowRejected("refused", str(error)) from None
    return {"reference": reference}


def _field(name: str, label: str, *aliases: str, **more: Any) -> FieldSpec:
    return FieldSpec(name, label=label, aliases=frozenset(aliases), **more)


PAYMENT_KIND: Final = ImportKind(
    code="billing.payments",
    daily=True,
    name="Payments received",
    permission="billing.payment.receive",
    money=True,
    fields=FieldSet(
        (
            _field(
                "account_number",
                "Customer number",
                "account number",
                required=True,
                keeps_text=True,
            ),
            _field("date", "Date", "paid on", value_type="date", required=True),
            _field(
                "amount",
                "Amount",
                "paid",
                value_type="decimal",
                decimals=3,
                required=True,
            ),
            _field("reference", "Reference", required=True, keeps_text=True),
            _field("currency", "Currency"),
            _field("paid_into", "Bank account", "paid into", keeps_text=True),
            _field("invoice_number", "For invoice", "invoice number", keeps_text=True),
            _field("another_payment", "Why it is another payment"),
            _field("other_money", "Why it is other money than the booked bank line"),
            _field("why_after_bounce", "Why, without a bank line (after a bounce)"),
            _field("paid_by", "Paid by another: reseller or contact"),
            _field("paid_by_name", "Payer's name"),
        )
    ),
    check=_check,
    write=_write,
    identity=_identity,
    exists=_exists,
    record_key=("reference",),
    locks=_turns,
    acquire=_take_turn,
)

module = ModuleManifest(
    code="billing_imports",
    version="0.1.0",
    joins=("billing", "imports", "customers"),
    effects=("none",),
    contributions=(Contribution(KINDS_POINT, PAYMENT_KIND),),
)
