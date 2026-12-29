"""Invoices, credit notes, receipts and statements as PDFs, and sending them.

``module_with_papers`` is billing with customers and the templates, rendering and
modules (loading payments from a file is the link with imports): the buttons then issue
the PDF and send it by the messages road, in one
save. A credit given on an invoice's page is sent at once. The layout is the
template ``billing.invoice``, ``billing.receipt`` or ``billing.statement``
(channel email, its HTML part) where one is published; else a plain one. The app
says where files are kept: ``install_billing_papers``.
"""

from __future__ import annotations

import html
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, fields, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from functools import partial
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

from dotmac_customers import CustomerRow, accounts_seen, customers_by_id, money_parties
from dotmac_document_rendering import (
    ACCESS_POINT,
    IssuedAccess,
    IssuedFiles,
    IssueError,
    IssueRequest,
    Keeping,
    MadePdf,
    issue_document,
    list_issued_documents,
    make_pdf,
    reprint_document,
)
from dotmac_document_rendering import module as rendering
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.channels import known_emails
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ContributionError,
    EventHandlerSpec,
    ExtensionPoint,
    Partner,
    active_contributions,
    missing_parts,
)
from dotmac_kernel.delivery_providers import AttachmentRef
from dotmac_kernel.display import company_day, company_zone
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import ActionRefused, ListContext, SaidRefusal, Worked
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.messaging.relay import ClaimedEvent
from dotmac_kernel.models import Party
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.record_actions import GivenFile
from dotmac_kernel.role_rights import current_staff
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_pages import SettingsField
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    register_specs,
    resolve,
    resolve_value,
)
from dotmac_template_studio import (
    NOTICE_POINT,
    NoticeType,
    RenderContext,
    raise_notice,
    reach_address,
    register_contexts,
    render_published_parts,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_billing import models, money_back, passing, pay_back, service, write_off
from dotmac_billing.account_gift import (
    hidden_debt_by_version,
    open_gift,
)
from dotmac_billing.account_statement import (
    GetAccountStatementV1,
    get_account_statement,
)
from dotmac_billing.bounce_rows import bounce_stands
from dotmac_billing.contracts import RecordDocumentArtifactV1
from dotmac_billing.keeping import (
    KEEP_ACCOUNT_PAPERS_MONTHS,
    KEEP_INVOICES_MONTHS,
    KEEP_RECEIPTS_MONTHS,
    accounts_of,
    documents_needed,
    needed_by_account,
)
from dotmac_billing.manifest import module as billing
from dotmac_billing.paper_buttons import (
    AFTER_TODAY,
    BEFORE_GIVEN,
    BOUNCED,
    COPIES,
    FIRST,
    INVOICE_FACTS,
    NO_FILES,
    NO_PERSON,
    NOT_MADE,
    PAPERS,
    PART_OF_ANOTHERS,
    PAY_LINK,
    PERIODS,
    PORTAL_STATEMENT_MONTHS,
    PORTAL_STATEMENT_MOST,
    PORTAL_STATEMENTS,
    TOO_MANY_MONTHS,
    VOIDED,
    WORKS,
    WRONG_DAYS,
)
from dotmac_billing.service import record_document_artifact

__all__ = ["install_billing_papers", "invoice_issued", "module_with_papers"]

SEND_WHEN_ISSUED: SettingSpec[bool] = SettingSpec(
    domain=SettingDomain("billing"),
    key="send_invoice_when_issued",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Send each invoice to the customer when it is issued",
)
register_specs([SEND_WHEN_ISSUED])

_INVOICE: Final = "billing.invoice"
_RECEIPT: Final = "billing.receipt"
_STATEMENT: Final = "billing.statement"
#: template -> (variables, {list: its columns}, label)
_LAYOUTS: Final[dict[str, tuple[tuple[str, ...], tuple[str, ...], str]]] = {
    _INVOICE: (
        (
            "title",
            "number",
            "date",
            "due",
            "seller",
            "seller_address",
            "seller_tax_number",
            "seller_email",
            "seller_phone",
            "customer",
            "customer_address",
            "customer_tax_number",
            "currency",
            "subtotal",
            "tax",
            "total",
            "goodwill",
            "pay_to",
            "earlier_invoices",
        ),
        ("description", "quantity", "price", "vat", "amount"),
        "An invoice or credit note",
    ),
    _RECEIPT: (
        ("title", "number", "date", "customer", "currency", "amount"),
        (),
        "A receipt",
    ),
    _STATEMENT: (
        (
            "title",
            "number",
            "customer",
            "currency",
            "first_day",
            "last_day",
            "opening_owed",
            "closing_owed",
            "closing_credit",
            "closing_prepaid",
        ),
        ("date", "entry", "owed", "credit", "prepaid"),
        "A statement of account",
    ),
}
register_contexts(
    *(
        RenderContext(
            code,
            variables=head,
            lists={"lines": columns} if columns else {},
            description=label,
        )
        for code, (head, columns, label) in _LAYOUTS.items()
    )
)


def _notice(code: str, label: str) -> NoticeType:
    return NoticeType(
        may_opt_out=False,
        code=code,
        label=label,
        variables=("number",),
        audiences=("recipient",),
        outside=("recipient",),
        channels=("email",),
        stale_after_hours=0,
        late_too=True,
        sample={"number": "INV-1"},
    )


_NOTICES: Final = {
    "invoice": _notice("billing.invoice_sent", "Invoice"),
    "credit_note": _notice("billing.credit_note_sent", "Credit note"),
    "receipt": _notice("billing.receipt_sent", "Receipt"),
    "statement": _notice("billing.statement_sent", "Statement of account"),
    "closing": _notice("billing.closing_statement_sent", "Closing statement"),
}
_PAY_NOTICE: Final = NoticeType(
    may_opt_out=False,
    code="billing.pay_link_sent",
    label="Pay link",
    variables=("number", "link"),
    audiences=("recipient",),
    outside=("recipient",),
    channels=("email",),
    stale_after_hours=0,
    sample={"number": "INV-1", "link": "https://example.com/link/show#sample"},
)


def _pay_back_notice(code: str, label: str) -> NoticeType:
    return NoticeType(
        may_opt_out=False,
        code=code,
        label=label,
        variables=("amount", "bank", "ending"),
        audiences=("recipient",),
        outside=("recipient",),
        channels=("email",),
        stale_after_hours=0,
        sample={"amount": "NGN 1,000.00", "bank": "000", "ending": "0000"},
    )


_PAY_BACK_NOTICES: Final = {
    "asked": _pay_back_notice("billing.pay_back_asked", "Credit asked back"),
    "sent": _pay_back_notice("billing.pay_back_sent", "Credit paid back"),
}


_BOUNCED_NOTICE: Final = NoticeType(
    may_opt_out=False,
    code="billing.payment_bounced",
    label="A payment did not go through",
    variables=("amount", "what"),
    audiences=("recipient",),
    outside=("recipient",),
    channels=("email",),
    stale_after_hours=0,
    sample={"amount": "NGN 1,000.00", "what": "INV-000001"},
)


def _tell_bounced(
    db: Session,
    tenant_id: UUID,
    customer_id: UUID,
    values: dict[str, str],
    key: str,
    account_id: UUID,
) -> None:
    people = money_parties(db, tenant_id, customer_id)
    if not people:
        return
    raise_notice(
        db,
        tenant_id,
        _BOUNCED_NOTICE,
        key=f"{_BOUNCED_NOTICE.code}:{key}",
        values=values,
        audiences={"recipient": tuple(people)},
        about=("billing.billing_account", account_id),
    )


money_back.TELL_BOUNCE[:] = [_tell_bounced]

_BOUNCED_STAFF_NOTICE: Final = NoticeType(
    code="billing.payment_bounced_staff",
    label="A customer's payment did not go through",
    variables=("customer", "amount", "what"),
    audiences=("recipient",),
    outside=(),
    channels=("email",),
    stale_after_hours=0,
    sample={"customer": "A customer", "amount": "NGN 1,000.00", "what": "INV-000001"},
)


def _tell_staff_bounced(
    db: Session,
    tenant_id: UUID,
    customer_id: UUID,
    values: dict[str, str],
    key: str,
    account_id: UUID,
) -> None:
    """Who may record payments keeps the accounts."""
    may = current_staff(db, tenant_id, code="billing.payment.receive")
    people = tuple(row[0] for row in db.execute(may))
    if not people:
        return
    raise_notice(
        db,
        tenant_id,
        _BOUNCED_STAFF_NOTICE,
        key=f"{_BOUNCED_STAFF_NOTICE.code}:{key}",
        values={
            "customer": _holder_name(db, tenant_id, customer_id) or str(customer_id),
            **values,
        },
        audiences={"recipient": people},
        about=("billing.billing_account", account_id),
    )


money_back.TELL_BOUNCE_STAFF[:] = [_tell_staff_bounced]


_SHORT_NOTICE: Final = NoticeType(
    may_opt_out=False,
    code="billing.paid_charge_short",
    label="Something paid needs more money",
    variables=("left", "what"),
    audiences=("recipient",),
    outside=("recipient",),
    channels=("email",),
    stale_after_hours=0,
    sample={"left": "NGN 750.00", "what": "Monthly service"},
)


def _tell_short(
    db: Session,
    tenant_id: UUID,
    customer_id: UUID,
    values: dict[str, str],
    key: str,
    account_id: UUID,
) -> None:
    people = money_parties(db, tenant_id, customer_id)
    if not people:
        return
    raise_notice(
        db,
        tenant_id,
        _SHORT_NOTICE,
        key=f"{_SHORT_NOTICE.code}:{key}",
        values=values,
        audiences={"recipient": tuple(people)},
        about=("billing.billing_account", account_id),
    )


money_back.TELL_SHORT[:] = [_tell_short]


def _holder_name(db: Session, tenant_id: UUID, customer_id: UUID) -> str | None:
    found = customers_by_id(db, scope=TenantScope(tenant_id), ids=[customer_id])
    customer = found.get(customer_id)
    return None if customer is None else str(customer.display_name)


def _tell_holder(
    db: Session,
    tenant_id: UUID,
    customer_id: UUID,
    what: str,
    values: dict[str, str],
    key: str,
    account_id: UUID,
) -> None:
    people = money_parties(db, tenant_id, customer_id)
    if not people:
        return
    notice = _PAY_BACK_NOTICES[what]
    raise_notice(
        db,
        tenant_id,
        notice,
        key=f"{notice.code}:{key}",
        values=values,
        audiences={"recipient": tuple(people)},
        about=("billing.billing_account", account_id),
    )


pay_back.HOLDER[:] = [(_holder_name, _tell_holder)]


def _ending_notice(code: str, label: str) -> NoticeType:
    return NoticeType(
        code=code,
        label=label,
        variables=("customer", "day"),
        audiences=("recipient",),
        outside=() if code.endswith("_staff") else ("recipient",),
        channels=("email",),
        stale_after_hours=0,
        sample={"customer": "Example Ltd", "day": "31 January 2027"},
    )


_TREATMENT_NOTICES: Final = (
    _ending_notice("billing.tax_treatment_ending", "Tax treatment ends soon"),
    _ending_notice(
        "billing.tax_treatment_ending_staff", "A customer's tax treatment ends soon"
    ),
)


class _TreatmentEnding:
    """Tax's teller: the holders of the right that sets it, and the customer."""

    def tell(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        customer_id: UUID,
        treatment_id: UUID,
        ends_on: date,
        tell_customer: bool,
    ) -> None:
        theirs, staff = _TREATMENT_NOTICES
        values = {
            "customer": _holder_name(db, tenant_id, customer_id) or str(customer_id),
            "day": f"{ends_on.day} {ends_on:%B %Y}",
        }
        may = current_staff(db, tenant_id, code="tax.customer_treatment.change")
        told = [(staff, tuple(row[0] for row in db.execute(may)))]
        if tell_customer:
            told.append((theirs, tuple(money_parties(db, tenant_id, customer_id))))
        for notice, people in told:
            if people:
                raise_notice(
                    db,
                    tenant_id,
                    notice,
                    key=f"{notice.code}:{treatment_id}:{ends_on.isoformat()}",
                    values=values,
                    audiences={"recipient": people},
                )


_TEXTS: Final = (
    MessageText(
        "billing.tax_treatment_ending",
        "Your tax treatment ends on {day}",
        "The tax treatment on the account of {customer} ends on {day}. After that "
        "day the usual tax applies. Send us the new proof if it continues.",
    ),
    MessageText(
        "billing.tax_treatment_ending_staff",
        "{customer}: tax treatment ends on {day}",
        "The tax treatment of {customer} ends on {day}. Record the new proof, "
        "or the usual tax applies from the day after.",
    ),
    MessageText(
        "billing.payment_bounced",
        "Your payment did not go through",
        "Your payment of {amount} did not go through, so what it paid ({what}) "
        "is not paid. Please pay again, online or by transfer.",
    ),
    MessageText(
        "billing.payment_bounced_staff",
        "{customer}: a payment did not go through",
        "The payment of {amount} from {customer} did not go through. What it "
        "paid ({what}) is open again.",
    ),
    MessageText(
        "billing.pay_back_asked",
        "A payment back to you was asked for",
        "{amount} is to be paid to your account at bank {bank} ending {ending}."
        " Tell us if you did not ask for this.",
    ),
    MessageText(
        "billing.pay_back_sent",
        "We have paid you back",
        "{amount} was sent to your account at bank {bank} ending {ending}.",
    ),
    MessageText(
        "billing.pay_link_sent",
        "Pay invoice {number}",
        "Invoice {number} can be paid here: {link}",
    ),
    MessageText(
        "billing.invoice_sent",
        "Invoice {number}",
        "Invoice {number} is attached.",
    ),
    MessageText(
        "billing.credit_note_sent",
        "Credit note {number}",
        "Credit note {number} is attached.",
    ),
    MessageText(
        "billing.receipt_sent",
        "Receipt {number}",
        "We received your payment. Receipt {number} is attached.",
    ),
    MessageText(
        "billing.closing_statement_sent",
        "Your closing statement",
        "Your closing statement {number} is attached.",
    ),
    MessageText(
        "billing.statement_sent",
        "Your statement of account",
        "Your statement of account {number} is attached.",
    ),
)


@dataclass(frozen=True, slots=True)
class _Installed:
    files: IssuedFiles
    make: Callable[[str], MadePdf]
    #: ``(db, tenant_id, record_type, record_id, file_id, actor_id, now)``.
    on_issued: Callable[..., None] | None


_installed: list[_Installed] = []


def install_billing_papers(
    files: IssuedFiles,
    *,
    make: Callable[[str], MadePdf] = make_pdf,
    on_issued: Callable[..., None] | None = None,
) -> None:
    _installed[:] = [_Installed(files, make, on_issued)]


@dataclass(frozen=True, slots=True)
class _Paper:
    template: str
    #: "invoice", "credit_note", "receipt" or "statement".
    kind: str
    record_type: str
    record_id: UUID
    request_key: str
    number: str
    #: The customer it is for; none where it goes to nobody.
    customer_id: UUID | None
    values: Mapping[str, Any]
    #: A voided invoice: never made or sent as if it were good.
    void: bool = False


def _money(value: Decimal, places: int) -> str:
    return f"{value.quantize(Decimal(1).scaleb(-places)):,}"


def _row(ctx: ListContext, model: Any, row_id: UUID) -> Any:
    return service._one(
        ctx.db, scope=TenantScope(ctx.tenant_id), model=model, row_id=row_id
    )


def _customer(ctx: ListContext, account: Any) -> CustomerRow:
    found = (
        {}
        if account.customer_id is None
        else customers_by_id(
            ctx.db, scope=TenantScope(ctx.tenant_id), ids=[account.customer_id]
        )
    )
    customer = found.get(account.customer_id)
    if customer is None:
        raise ActionRefused(NO_PERSON)
    return customer


def _party(who: str, snapshot: Any, *contacts: str) -> dict[str, str]:
    """A party as it was frozen on the invoice when it was issued."""
    held = snapshot or {}
    address = held.get("address") or {}
    identifiers = {
        item["identifier_type"]: item["identifier_value"]
        for item in held.get("registered_identifiers") or ()
    }
    return {
        who: str(held.get("legal_name", "")),
        f"{who}_address": ", ".join(
            str(address[part])
            for part in (
                "line_one",
                "line_two",
                "city",
                "region",
                "postal_code",
                "country_code",
            )
            if address.get(part)
        ),
        **{
            f"{who}_{name}": str(identifiers.get(name, ""))
            for name in ("tax_number", *contacts)
        },
    }


def _invoice_paper(ctx: ListContext, document_id: UUID) -> _Paper:
    document = _row(ctx, models.BillingDocument, document_id)
    if document.lifecycle != "issued" or document.document_number is None:
        raise ActionRefused(NOT_MADE)
    account = _row(ctx, models.BillingAccount, document.billing_account_id)
    # from before the account was given to its customer: not sent to them
    receiver = (
        None
        if _from_before_the_gift(ctx.db, ctx.tenant_id, document)
        else account.customer_id
    )
    line = models.DocumentLine
    lines = ctx.db.scalars(
        select(line)
        .where(line.tenant_id == ctx.tenant_id, line.document_id == document.id)
        .order_by(line.line_number)
    ).all()
    places = document.minor_units
    pay = document.payment_instructions or {}
    title = "Credit note" if document.document_kind == "credit_note" else "Invoice"
    said = partial(company_day, ctx.db, ctx.tenant_id)
    return _Paper(
        _INVOICE,
        "credit_note" if document.document_kind == "credit_note" else "invoice",
        "billing.billing_invoice",
        document.id,
        f"billing.invoice:{document.id}",
        document.document_number,
        receiver,
        {
            "title": title,
            "number": document.document_number,
            "date": f"{said(document.issued_at):%Y-%m-%d}",
            "due": ""
            if document.due_at is None
            else f"{said(document.due_at):%Y-%m-%d}",
            **_party("seller", document.seller_snapshot, "email", "phone"),
            **_party("customer", document.customer_snapshot),
            "currency": document.currency,
            "subtotal": _money(document.subtotal, places),
            "tax": _money(document.tax_total, places),
            "total": _money(document.grand_total, places),
            "goodwill": _goodwill_on(ctx, document.id, places),
            "earlier_invoices": _replaces(ctx, document),
            "pay_to": ", ".join(
                str(pay[name])
                for name in (
                    "bank_name",
                    "account_name",
                    "account_reference",
                    "narrative",
                )
                if pay.get(name)
            )
            if title == "Invoice"
            else "",
            "lines": [
                {
                    "description": row.description,
                    "quantity": f"{row.quantity.normalize():f}",
                    "price": _money(row.unit_amount, places),
                    "vat": _money(row.tax_amount, places),
                    "amount": _money(row.total_amount, places),
                }
                for row in lines
            ],
        },
        void=_voided(ctx.db, ctx.tenant_id, document.id),
    )


def _refuse_bounced(ctx: ListContext, payment: Any) -> None:
    """No receipt, by any road, for a payment of which money did not come in. A
    receipt already issued stays as it is."""
    gone = models.BouncedMoney
    if not ctx.db.scalar(
        select(gone.id)
        .where(
            gone.tenant_id == ctx.tenant_id,
            gone.settlement_id == payment.id,
            bounce_stands(),
        )
        .limit(1)
    ):
        return
    left = money_back.left_after_bounce(ctx.db, TenantScope(ctx.tenant_id), payment)
    if left <= 0:
        raise ActionRefused(BOUNCED)
    raise SaidRefusal(
        "Part of this payment did not come in or was given back:"
        f" {_money(left, payment.minor_units)} {payment.currency} of it stays."
        " It has no receipt"
    )


def _replaces(ctx: ListContext, document: Any) -> str:
    """What a restore makes an invoice say (D-1795). Empty: nothing."""
    if document.replaces_until is None:
        return ""
    until = company_day(ctx.db, ctx.tenant_id, document.replaces_until)
    since = document.replaces_from
    sent = (
        f"before {until:%d %B %Y}"
        if since is None
        else f"between {company_day(ctx.db, ctx.tenant_id, since):%d %B %Y} "
        f"and {until:%d %B %Y}"
    )
    return f"Replaces any earlier invoice for the same service and period sent {sent}."


def _goodwill_on(ctx: ListContext, document_id: UUID, places: int) -> str:
    """Goodwill used on the invoice, said apart from money. Empty: none."""
    effect, grant = models.NonCashCreditEffect, models.NonCashCreditGrant
    used = -ctx.db.scalar(
        select(func.coalesce(func.sum(effect.availability_delta), 0))
        .join(
            grant, (grant.id == effect.grant_id) & (grant.tenant_id == effect.tenant_id)
        )
        .where(
            effect.tenant_id == ctx.tenant_id,
            effect.document_id == document_id,
            grant.category != write_off.WRITE_OFF,
        )
    )
    return _money(used, places) if used else ""


def _receipt_paper(
    ctx: ListContext, settlement_id: UUID, *, to_keep: bool = False
) -> _Paper:
    """``to_keep``: made for staff to hand over, never sent or copied."""
    payment = _row(ctx, models.ConfirmedSettlement, settlement_id)
    _refuse_bounced(ctx, payment)
    if passing.is_part(payment):
        raise ActionRefused(PART_OF_ANOTHERS)
    account = _row(ctx, models.BillingAccount, payment.billing_account_id)
    # the receipt says who paid: the customer of today didn't
    gift = _paid_before_the_gift(ctx, payment)
    if gift is None:
        customer = _customer(ctx, account)
        name, receiver = customer.display_name, customer.id
        request_key = f"billing.receipt:{payment.id}"
    elif to_keep and gift.holder_name:
        name, receiver = gift.holder_name, None
        # its own key: never the paper a later send would hand out
        request_key = f"billing.receipt:{payment.id}:holder"
    else:
        raise ActionRefused(BEFORE_GIVEN)
    number = payment.source_settlement_key
    said = partial(company_day, ctx.db, ctx.tenant_id)
    return _Paper(
        _RECEIPT,
        "receipt",
        "billing.billing_payment",
        payment.id,
        request_key,
        number,
        receiver,
        {
            "title": "Receipt",
            "number": number,
            "date": f"{said(payment.occurred_at):%Y-%m-%d}",
            "customer": name,
            "currency": payment.currency,
            "amount": _money(payment.amount, payment.minor_units),
        },
    )


def _paid_before_the_gift(ctx: ListContext, payment: Any) -> Any:
    """The gift, where this payment is from before it and the customer is not to
    see it: saved before, or paid on an earlier day and recorded after."""
    gift = open_gift(ctx.db, ctx.tenant_id, payment.billing_account_id)
    if gift is None or gift.sees_earlier:
        return None
    if payment.created_at < gift.given_at:
        return gift
    zone = company_zone(ctx.db, ctx.tenant_id)
    paid, given = payment.occurred_at, gift.given_at
    return (
        gift if paid.astimezone(zone).date() < given.astimezone(zone).date() else None
    )


def _as_the_customer_sees(
    statement: Any,
    held: Mapping[int, Decimal],
    later: Iterable[int],
    places: int,
    *,
    day: Callable[[datetime], date],
) -> tuple[Decimal, Decimal, list[dict[str, str]]]:
    """Opening owed, closing owed and the lines, without what the hidden
    invoices asked at each posting (``held``, by ledger version; ``later`` are
    the versions booked after the statement's days). Opening and the lines add
    up to closing: each posting loses exactly the change of the hidden debt."""

    def changed(version: int) -> Decimal:
        return held.get(version, Decimal(0)) - held.get(version - 1, Decimal(0))

    after = sum((changed(version) for version in later), Decimal(0))
    within = sum((changed(row.source_version) for row in statement.lines), Decimal(0))
    hidden = held.get(statement.watermark_version, Decimal(0)) - after - within
    opening = statement.opening.receivable.amount - hidden
    lines = []
    for row in statement.lines:
        taken = changed(row.source_version)
        owed = row.delta.receivable.amount - taken
        credit = row.delta.available_credit.amount
        prepaid = row.delta.prepaid_funding.amount
        entry = row.group_kind.replace("_", " ")
        if taken and not owed:
            if not credit and not prepaid:
                continue  # only a debt the reader never had changed
            entry = (
                "put on an earlier invoice"
                if credit + prepaid < 0
                else "from an earlier invoice"
            )
        lines.append(
            {
                "date": f"{day(row.occurred_at):%Y-%m-%d}",
                "entry": entry,
                "owed": _money(owed, places),
                "credit": _money(credit, places),
                "prepaid": _money(prepaid, places),
            }
        )
    closing = statement.closing.receivable.amount - hidden - within
    return opening, closing, lines


def _statement_paper(
    ctx: ListContext,
    account_id: UUID,
    first: date,
    last: date,
    *,
    since: datetime | None = None,
) -> _Paper:
    """``since``: the statement starts at that moment of its first day, with
    what stood then as its opening amounts."""
    if last < first:
        raise ActionRefused(WRONG_DAYS)
    account = _row(ctx, models.BillingAccount, account_id)
    customer = _customer(ctx, account)
    scope = TenantScope(ctx.tenant_id)
    currency = service._money(
        Decimal(0), account.currency, account.minor_units
    ).currency
    statement = get_account_statement(
        ctx.db,
        scope=scope,
        request=GetAccountStatementV1(
            scope,
            account.id,
            currency,
            since
            or datetime.combine(first, time.min, company_zone(ctx.db, ctx.tenant_id)),
            datetime.combine(
                last + timedelta(days=1),
                time.min,
                company_zone(ctx.db, ctx.tenant_id),
            ),
        ),
    )
    places = account.minor_units
    number = f"{first:%Y-%m-%d} to {last:%Y-%m-%d}"
    # a statement of days before the account was given stays with staff
    gift = open_gift(ctx.db, ctx.tenant_id, account.id)
    receiver: UUID | None = customer.id
    if since is None and gift is not None and not gift.sees_earlier:
        zone = company_zone(ctx.db, ctx.tenant_id)
        if first <= gift.given_at.astimezone(zone).date():
            receiver = None
    closing = statement.closing
    # what was owed on invoices its customer is not shown is not asked of them
    held: dict[int, Decimal] = {}
    later: list[int] = []
    if receiver is not None:
        held = hidden_debt_by_version(
            ctx.db, ctx.tenant_id, account.id, statement.watermark_version
        )
    if held:
        group = models.PostingGroup
        later = list(
            ctx.db.scalars(
                select(group.source_version).where(
                    group.tenant_id == ctx.tenant_id,
                    group.billing_account_id == account.id,
                    group.source_version <= statement.watermark_version,
                    group.occurred_at >= statement.occurred_to,
                )
            )
        )
    opening_owed, closing_owed, rows = _as_the_customer_sees(
        statement,
        held,
        later,
        places,
        day=lambda at: company_day(ctx.db, ctx.tenant_id, at),
    )
    return _Paper(
        _STATEMENT,
        "statement",
        "billing.billing_account",
        account.id,
        # the statement's seal: a later posting makes another paper
        f"billing.statement:{statement.digest}",
        number,
        receiver,
        {
            "title": "Statement of account",
            "number": number,
            "customer": customer.display_name,
            "currency": account.currency,
            "first_day": f"{first:%Y-%m-%d}",
            "last_day": f"{last:%Y-%m-%d}",
            "opening_owed": _money(opening_owed, places),
            "closing_owed": _money(closing_owed, places),
            "closing_credit": _money(closing.available_credit.amount, places),
            "closing_prepaid": _money(closing.prepaid_funding.amount, places),
            "lines": rows,
        },
    )


#: A module that still has something to bill when a customer leaves contributes
#: a Partner whose target has ``lines(ctx, account_id) -> [(words, amount)]``,
#: by reading only, and ``bill(ctx, account_id)``, in the same save.
FINAL_BILL_POINT: Final = "billing.final_bill"


def _final_parts() -> list[Any]:
    try:
        found: Any = active_contributions(FINAL_BILL_POINT)
    except ContributionError:
        return []
    return [entry.target for entry in found]


def _closing_whole() -> None:
    """A closing bill without a switched-off module's lines would look whole."""
    if missing := missing_parts(FINAL_BILL_POINT):
        raise SaidRefusal(
            f"Not while {' and '.join(missing)} is switched off: the closing "
            "bill would miss it."
        )


def closing_first(ctx: ListContext, account_id: str) -> None:
    """A part that locks its own records takes them before billing takes the
    account, as its runs do: ``hold(ctx, account_id)``, where it has one."""
    _closing_whole()
    for part in _final_parts():
        hold = getattr(part, "hold", None)
        if hold is not None:
            hold(ctx, UUID(account_id))


def _closing_works(
    ctx: ListContext, account_id: UUID, *, statement: bool = True
) -> Worked:
    _closing_whole()
    account = _row(ctx, models.BillingAccount, account_id)
    effect = models.PostingEffect
    sums = dict(
        ctx.db.execute(
            select(effect.lane, func.sum(effect.amount_delta))
            .where(
                effect.tenant_id == ctx.tenant_id,
                effect.billing_account_id == account.id,
            )
            .group_by(effect.lane)
        ).all()
    )

    # what another customer passed on is not this one's unused money (D-887)
    parts = passing.unused_on_parts(ctx.db, TenantScope(ctx.tenant_id), account.id)

    def said(*lanes: str, less: Decimal = Decimal(0)) -> str:
        total = sum((Decimal(sums.get(lane) or 0) for lane in lanes), Decimal(0)) - less
        return f"{_money(total, account.minor_units)} {account.currency}"

    rows = [
        (words, amount)
        for part in _final_parts()
        for words, amount in part.lines(ctx, account.id)
    ]
    rows += [
        ("Still owed now", said("receivable")),
        ("Unused money now", said("available_credit", "prepaid_funding", less=parts)),
    ]
    if statement:
        rows += [
            (f"The statement goes to {name}", address)
            for name, address in _goes_to(ctx, account.id)
        ]
    return Worked(columns=("", "Amount"), rows=tuple(rows))


def _no_bill_left_out(ctx: ListContext, account_id: UUID) -> None:
    """No closing statement goes out without its bill (D-1795): whatever still
    waits for its invoice refuses the whole press, which then saves nothing. A
    part says so with ``still_waiting(ctx, account_id) -> [words]``."""
    waiting = [
        words
        for part in _final_parts()
        if (asks := getattr(part, "still_waiting", None)) is not None
        for words in asks(ctx, account_id)
    ]
    if waiting:
        raise SaidRefusal(
            f"Not sent: {len(waiting)} charge(s) still wait for their invoice "
            f'({"; ".join(waiting[:3])}). Press "Bill what is left, no '
            'statement" first; then answer or stop each in Charges waiting.'
        )


def _closing_list(
    ctx: ListContext, account_id: UUID, values: Mapping[str, Any]
) -> None:
    """The last bill without its statement: what can't be billed is kept
    waiting, where a person answers or stops it."""
    _closing_whole()
    account = models.BillingAccount
    ctx.db.execute(
        select(account.id)
        .where(account.tenant_id == ctx.tenant_id, account.id == account_id)
        .with_for_update()
    )
    confirm_worked()  # a sum that changed since is shown again (D-1921)
    for part in _final_parts():
        part.bill(ctx, account_id)


def _closing_send(
    ctx: ListContext, account_id: UUID, values: Mapping[str, Any]
) -> None:
    """The last bill, then everything on the account up to today. Pays nothing
    back."""
    _closing_whole()
    account = models.BillingAccount
    ctx.db.execute(
        select(account.id)
        .where(account.tenant_id == ctx.tenant_id, account.id == account_id)
        .with_for_update()
    )
    confirm_worked()
    for part in _final_parts():
        part.bill(ctx, account_id)
    _no_bill_left_out(ctx, account_id)
    group = models.PostingGroup
    first = ctx.db.scalar(
        select(func.min(group.occurred_at)).where(
            group.tenant_id == ctx.tenant_id, group.billing_account_id == account_id
        )
    )
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    # an account given without what was on it: its statement begins at the gift
    gift = open_gift(ctx.db, ctx.tenant_id, account_id)
    since = None
    start = today if first is None else company_day(ctx.db, ctx.tenant_id, first)
    if gift is not None and not gift.sees_earlier:
        # always at the gift: a charge dated at midnight company time may still
        # be the gift's own day in UTC
        given = gift.given_at.astimezone(company_zone(ctx.db, ctx.tenant_id)).date()
        since, start = gift.given_at, min(given, today)
    paper = _statement_paper(ctx, account_id, start, today, since=since)
    closing = replace(
        paper,
        kind="closing",
        request_key=paper.request_key.replace("statement", "closing"),
        values={**paper.values, "title": "Closing statement"},
    )
    if not _send(ctx, closing):
        raise ActionRefused(NO_PERSON)


def _statement_copy(ctx: ListContext, account_id: UUID) -> GivenFile:
    """The last months up to today, made now. An issued file of the account may
    be of other days, so none is given again."""
    if not _installed:
        raise ActionRefused(NO_FILES)
    months = int(
        resolve_value(
            ctx.db,
            PORTAL_STATEMENT_MONTHS.domain,
            PORTAL_STATEMENT_MONTHS.key,
            tenant_id=ctx.tenant_id,
        )
    )
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    year, month = divmod(today.year * 12 + today.month - 1 - (months - 1), 12)
    return _statement_file(ctx, account_id, date(year, month + 1, 1), today)


def _statement_period(
    ctx: ListContext, account_id: UUID, first: date, last: date
) -> GivenFile:
    """A customer's own days: none after today, and no more months than set."""
    if last > company_day(ctx.db, ctx.tenant_id, ctx.now):
        raise ActionRefused(AFTER_TODAY)
    spec = PORTAL_STATEMENT_MOST
    months = int(resolve_value(ctx.db, spec.domain, spec.key, tenant_id=ctx.tenant_id))
    year, month = divmod(last.year * 12 + last.month - 1 - (months - 1), 12)
    if first < date(max(year, 1), month + 1, 1):
        raise ActionRefused(TOO_MANY_MONTHS)
    return _statement_file(ctx, account_id, first, last)


def _statement_file(
    ctx: ListContext, account_id: UUID, first: date, last: date
) -> GivenFile:
    """The statement staff make, for these days, given without being issued."""
    if not _installed:
        raise ActionRefused(NO_FILES)
    paper = _statement_paper(ctx, account_id, first, last)
    try:
        body = _installed[0].make(_layout(ctx, paper)[0]).payload
    except (IssueError, ValueError) as error:
        raise ActionRefused(NOT_MADE) from error
    name = f"statement-{paper.number}.pdf".replace(" ", "-")
    return GivenFile(name, "application/pdf", body)


def _plain(paper: _Paper) -> str:
    head, columns, _label = _LAYOUTS[paper.template]
    values = paper.values

    def cells(row: Sequence[str], tag: str = "td") -> str:
        return "".join(f"<{tag}>{html.escape(text)}</{tag}>" for text in row)

    facts = "".join(
        f"<p>{name.replace('_', ' ').capitalize()}: {html.escape(values[name])}</p>"
        for name in head
        if name not in ("title", "number") and values[name]
    )
    table = ""
    if columns:
        table = (
            f"<table><tr>{cells([c.capitalize() for c in columns], 'th')}</tr>"
            + "".join(
                f"<tr>{cells([row[c] for c in columns])}</tr>"
                for row in values["lines"]
            )
            + "</table>"
        )
    return (
        "<!doctype html><meta charset='utf-8'>"
        f"<h1>{html.escape(values['title'])} {html.escape(paper.number)}</h1>"
        f"{facts}{table}"
    )


def _voided(db: Session, tenant_id: UUID, document_id: UUID) -> bool:
    event = models.DocumentEvent
    return (
        db.scalar(
            select(event.id)
            .where(
                event.tenant_id == tenant_id,
                event.document_id == document_id,
                event.event_kind == "voided",
            )
            .limit(1)
        )
        is not None
    )


_VOID_MARK: Final = (
    '<div style="font-size:72px;font-weight:bold;color:#b00020;'
    'border:6px solid #b00020;text-align:center">VOID</div>'
)


def _marked_void(page: str) -> str:
    """The page with the mark above everything on it."""
    head, body, rest = page.partition("<body")
    if not body:
        return _VOID_MARK + page
    tag, end, content = rest.partition(">")
    return f"{head}{body}{tag}{end}{_VOID_MARK}{content}"


def _layout(ctx: ListContext, paper: _Paper) -> tuple[str, str]:
    """The page, and which layout drew it."""
    try:
        made = render_published_parts(
            ctx.db, ctx.tenant_id, paper.template, "email", paper.values
        )
    except (NotFoundError, ConflictError):
        return _plain(paper), "built-in"
    return (made.html, made.ref) if made.html else (_plain(paper), "built-in")


def _issue(ctx: ListContext, paper: _Paper) -> tuple[UUID, str]:
    """The issued PDF of the paper, made once per request key."""
    if paper.void:
        raise ActionRefused(VOIDED)
    if not _installed:
        raise ActionRefused(NO_FILES)
    said = _installed[0]
    page, drawn = _layout(ctx, paper)
    name = f"{paper.kind}-{paper.number}.pdf".replace("/", "-").replace(" ", "-")
    actor = UUID(str(ctx.actor_id))
    try:
        issued = issue_document(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            request=IssueRequest(
                request_key=paper.request_key,
                record_type=paper.record_type,
                record_id=paper.record_id,
                template_code=paper.template,
                template_version="1",
                layout_ref=drawn,
                issued_by=actor,
                issued_at=ctx.now,
                filename=name,
            ),
            render=lambda _number: said.make(page),
            files=said.files,
        )
    except (IssueError, ValueError) as error:
        raise ActionRefused(NOT_MADE) from error
    _keep(ctx, paper, issued)
    if said.on_issued is not None:
        said.on_issued(
            ctx.db,
            ctx.tenant_id,
            paper.record_type,
            paper.record_id,
            issued.file_id,
            actor,
            ctx.now,
        )
    return issued.id, name


def _keep(ctx: ListContext, paper: _Paper, issued: Any) -> None:
    """Billing's own record that this file is the invoice's official one, with
    its fingerprint. Once; the same file again changes nothing."""
    if paper.record_type != "billing.billing_invoice":
        return
    db, tenant_id, document_id = ctx.db, ctx.tenant_id, paper.record_id
    artifact, fact = models.DocumentArtifact, models.InvoiceDocumentFact
    if db.scalar(
        select(artifact.id)
        .where(artifact.tenant_id == tenant_id, artifact.document_id == document_id)
        .limit(1)
    ):
        return
    event = models.DocumentEvent
    if db.scalar(
        select(event.id)
        .where(
            event.tenant_id == tenant_id,
            event.document_id == document_id,
            event.event_kind == "voided",
        )
        .limit(1)
    ):
        return
    said = db.scalar(
        select(fact)
        .where(fact.tenant_id == tenant_id, fact.document_id == document_id)
        .order_by(fact.fact_version.desc())
        .limit(1)
    )
    if said is None:
        return
    scope = TenantScope(tenant_id)
    record_document_artifact(
        db,
        scope=scope,
        command=RecordDocumentArtifactV1(
            scope=scope,
            fact_id=said.id,
            invoice_id=document_id,
            fact_version=said.fact_version,
            media_type="application/pdf",
            file_id=issued.file_id,
            checksum_sha256=issued.fingerprint.removeprefix("sha256:"),
            byte_length=issued.size_bytes,
            renderer_code="document_rendering",
            renderer_version=rendering.version,
            template_version=f"{issued.template_code}:{issued.template_version}",
            presentation_model_digest=said.presentation_model_digest,
            rendered_at=issued.issued_at,
            correlation_id=f"issued:{issued.id}",
        ),
    )


def _copy(ctx: ListContext, paper: _Paper) -> GivenFile:
    """A copy to take away, by reading only: the file that was issued, where
    there is one, else the paper as it would be issued now."""
    if not _installed:
        raise ActionRefused(NO_FILES)
    said = _installed[0]
    scope = TenantScope(ctx.tenant_id)
    name = f"{paper.kind}-{paper.number}.pdf".replace("/", "-").replace(" ", "-")
    issued = list_issued_documents(
        ctx.db,
        scope=scope,
        record_type=paper.record_type,
        record_id=paper.record_id,
        limit=1,
    )
    try:
        if paper.void:
            # a fresh copy that says so; the file that was issued stays as it is
            marked = said.make(_marked_void(_layout(ctx, paper)[0])).payload
            return GivenFile(
                name.replace(".pdf", "-void.pdf"), "application/pdf", marked
            )
        body = (
            reprint_document(
                ctx.db, scope=scope, document_id=issued[0].id, files=said.files
            )
            if issued
            else said.make(_layout(ctx, paper)[0]).payload
        )
    except (IssueError, ValueError) as error:
        raise ActionRefused(NOT_MADE) from error
    return GivenFile(name, "application/pdf", body)


def _send(ctx: ListContext, paper: _Paper) -> int:
    """To the customer and the contacts marked for money. Returns how many."""
    if paper.customer_id is None:
        return 0
    people = money_parties(ctx.db, ctx.tenant_id, paper.customer_id)
    if not people:
        return 0
    document_id, name = _issue(ctx, paper)
    notice = _NOTICES[paper.kind]
    return raise_notice(
        ctx.db,
        ctx.tenant_id,
        notice,
        key=f"{notice.code}:{document_id}:{ctx.key}",
        values={"number": paper.number},
        audiences={"recipient": tuple(people)},
        attachments=(
            AttachmentRef("issued_document", str(document_id), name, "application/pdf"),
        ),
        about=("customers.customer", paper.customer_id),
    )


def _goes_to(ctx: ListContext, billing_account_id: UUID) -> list[tuple[str, str]]:
    """Who a statement sent now reaches, and on what address: shown to the
    person before they send it."""
    account = _row(ctx, models.BillingAccount, billing_account_id)
    customer = _customer(ctx, account)
    return [
        (
            ctx.db.get(Party, party).display_name,
            reach_address(ctx.db, ctx.tenant_id, party) or "no e-mail address",
        )
        for party in money_parties(ctx.db, ctx.tenant_id, customer.id)
    ]


def _statement_works(ctx: ListContext, account_id: UUID) -> Worked:
    return Worked(columns=("Goes to", "Address"), rows=tuple(_goes_to(ctx, account_id)))


def _buttons(
    name: str, paper_of: Callable[[ListContext, UUID, Mapping[str, Any]], _Paper]
) -> None:
    def make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        _issue(ctx, paper_of(ctx, record_id, values))

    def send(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        confirm_worked()  # asks nothing unless the page showed who it goes to
        if not _send(ctx, paper_of(ctx, record_id, values)):
            raise ActionRefused(NO_PERSON)

    PAPERS[f"{name}.pdf"] = make
    PAPERS[f"{name}.send"] = send


def _day(value: Any) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def _payers_of(
    db: Session, tenant_id: UUID, invoice_id: UUID
) -> tuple[Any, list[UUID]]:
    """The invoice and whom the customer is written to about money."""
    document = db.get(models.BillingDocument, invoice_id)
    if document is None or document.tenant_id != tenant_id:
        return None, []
    account = db.get(models.BillingAccount, document.billing_account_id)
    if account is None or account.customer_id is None:
        return document, []
    if _from_before_the_gift(db, tenant_id, document):
        return document, []
    return document, money_parties(db, tenant_id, account.customer_id)


def _from_before_the_gift(db: Session, tenant_id: UUID, document: Any) -> bool:
    """Whether the customer of the account is not to see this document or
    payment."""
    gift = open_gift(db, tenant_id, document.billing_account_id)
    return (
        gift is not None
        and not gift.sees_earlier
        and document.created_at < gift.given_at
    )


def _invoice_facts(
    db: Session, tenant_id: UUID, invoice_id: UUID
) -> tuple[str, frozenset[str]]:
    """The invoice's number and the addresses the customer is known by."""
    document, people = _payers_of(db, tenant_id, invoice_id)
    if document is None:
        return "", frozenset()
    return document.document_number, known_emails(db, tenant_id, people)


def _send_pay_link(ctx: ListContext, invoice_id: UUID, _: Mapping[str, Any]) -> None:
    document, people = _payers_of(ctx.db, ctx.tenant_id, invoice_id)
    if not people or not PAY_LINK:
        raise ActionRefused(NO_PERSON)
    link = PAY_LINK[0][0](ctx, invoice_id)
    raise_notice(
        ctx.db,
        ctx.tenant_id,
        _PAY_NOTICE,
        key=f"{_PAY_NOTICE.code}:{invoice_id}:{ctx.key}",
        values={"number": document.document_number, "link": link},
        audiences={"recipient": tuple(people)},
        about=("billing.billing_invoice", invoice_id),
    )


def _end_pay_link(ctx: ListContext, invoice_id: UUID, _: Mapping[str, Any]) -> None:
    if PAY_LINK:
        PAY_LINK[0][1](ctx, invoice_id)


PAPERS["invoice.pay_link"] = _send_pay_link
PAPERS["invoice.end_pay_link"] = _end_pay_link
INVOICE_FACTS[:] = [_invoice_facts]


def _after_credit(ctx: ListContext, note_id: UUID, _: Mapping[str, Any]) -> None:
    """A new credit note's paper is made; it is mailed by itself only where the
    company sends invoices when issued (the Send button stays). One who can't be
    written to still gets the credit; a PDF that can't be made stops the save."""
    send = resolve(ctx.db, SEND_WHEN_ISSUED, tenant_id=ctx.tenant_id)
    if not send and not _installed:
        return  # no files are kept here, as for an invoice
    paper = _invoice_paper(ctx, note_id)
    _issue(ctx, paper)
    if send:
        _send(ctx, paper)


def invoice_issued(event: ClaimedEvent, db: Session) -> None:
    """Billing's document fact of an issued invoice, by whatever road it was
    issued: its file is made and kept, and it is sent as the Send button sends
    it where the setting is on. A credit note is the Credit button's."""
    fact = event.payload
    if fact.get("document_kind") != "invoice" or fact.get("document_state") != "issued":
        return
    send = resolve(db, SEND_WHEN_ISSUED, tenant_id=event.tenant_id)
    if not send and not _installed:
        return
    document_id = UUID(str(fact["invoice_id"]))
    wording = models.DocumentEvent
    said = db.scalar(
        select(wording.actor_ref)
        .where(
            wording.tenant_id == event.tenant_id,
            wording.document_id == document_id,
            wording.event_kind == "issued",
        )
        .limit(1)
    )
    try:
        actor = UUID(str(said))
    except ValueError:
        actor = UUID(int=0)  # issued by no person
    ctx: Any = SimpleNamespace(
        db=db,
        tenant_id=event.tenant_id,
        actor_id=actor,
        now=datetime.now(UTC),
        # a redelivery is the same message
        key="issued",
    )
    paper = _invoice_paper(ctx, document_id)
    if paper.void:
        return
    _issue(ctx, paper)
    if send:
        _send(ctx, paper)


_buttons("invoice", lambda ctx, row, _: _invoice_paper(ctx, row))
_buttons("receipt", lambda ctx, row, _: _receipt_paper(ctx, row))
# only "Make receipt" may name who held the account before: it reaches nobody
PAPERS["receipt.pdf"] = lambda ctx, row, _: _issue(
    ctx, _receipt_paper(ctx, row, to_keep=True)
)
_buttons(
    "statement",
    lambda ctx, row, values: _statement_paper(
        ctx, row, _day(values["first_day"]), _day(values["last_day"])
    ),
)
PAPERS["invoice.credited"] = _after_credit
PAPERS["closing.send"] = _closing_send
PAPERS["closing.list"] = _closing_list
FIRST["closing.list"] = closing_first
WORKS["closing.send"] = _closing_works
WORKS["closing.list"] = lambda ctx, account_id: _closing_works(
    ctx, account_id, statement=False
)
WORKS["statement.send"] = _statement_works
FIRST["closing.send"] = closing_first
COPIES["invoice"] = lambda ctx, row: _copy(ctx, _invoice_paper(ctx, row))
COPIES["statement"] = _statement_copy


COPIES["receipt"] = lambda ctx, row: _copy(ctx, _receipt_paper(ctx, row))
PERIODS["statement"] = _statement_period


def _paper_about(model: Any) -> Any:
    def about(
        db: Session, tenant_id: UUID, ids: Sequence[UUID]
    ) -> dict[UUID, frozenset[UUID]]:
        accounts = accounts_of(db, tenant_id, model, ids)
        seen = accounts_seen(tenant_id).subquery()
        parties = dict(
            db.execute(
                select(models.BillingAccount.id, seen.c.party_id)
                .join(seen, seen.c.id == models.BillingAccount.customer_id)
                .where(
                    models.BillingAccount.tenant_id == tenant_id,
                    models.BillingAccount.id.in_(set(accounts.values())),
                )
            ).all()
        )
        return {
            record: frozenset({parties[account]})
            for record, account in accounts.items()
            if parties.get(account) is not None
        }

    return about


INVOICES: Final = Keeping(
    KEEP_INVOICES_MONTHS, documents_needed, _paper_about(models.BillingDocument)
)
RECEIPTS: Final = Keeping(
    KEEP_RECEIPTS_MONTHS,
    needed_by_account(models.ConfirmedSettlement),
    _paper_about(models.ConfirmedSettlement),
)
ACCOUNT_PAPERS: Final = Keeping(
    KEEP_ACCOUNT_PAPERS_MONTHS,
    needed_by_account(models.BillingAccount),
    _paper_about(models.BillingAccount),
)

_DECLARED: Final = {f.name: getattr(billing, f.name) for f in fields(billing) if f.init}


def _keep_papers(files: Any) -> None:
    if not _installed:  # an application's own stays
        install_billing_papers(files)


module_with_papers: ModuleManifest = module_manifest(
    **{
        **_DECLARED,
        # what the papers require is no longer only "used when there"
        "works_with": tuple(
            w for w in billing.works_with if w not in ("customers", "template_studio")
        ),
        "dependencies": (
            *billing.dependencies,
            "customers",
            "document_rendering",
            "template_studio",
        ),
        "settings_pages": tuple(
            replace(
                page,
                fields=(
                    *page.fields,
                    SettingsField(
                        "billing",
                        SEND_WHEN_ISSUED.key,
                        "switch",
                        section="money",
                        checks=(),
                    ),
                    SettingsField(
                        "billing",
                        PORTAL_STATEMENTS.key,
                        "switch",
                        section="money",
                        checks=(),
                    ),
                    SettingsField(
                        "billing",
                        PORTAL_STATEMENT_MONTHS.key,
                        "number",
                        section="money",
                        checks=(),
                    ),
                    SettingsField(
                        "billing",
                        PORTAL_STATEMENT_MOST.key,
                        "number",
                        section="money",
                        checks=(),
                    ),
                ),
            )
            if page.code == "billing.money"
            else page
            for page in billing.settings_pages
        ),
        "event_handlers": (
            *billing.event_handlers,
            *(
                EventHandlerSpec(
                    event_type=f"billing.invoice.document.fact.v{version}",
                    name=f"billing.send_issued_v{version}",
                    handler="dotmac_billing.papers:invoice_issued",
                    # Invoices issued while billing was off are not sent late.
                    after_absence="nothing",
                )
                for version in (1, 2, 3)
            ),
        ),
        "extension_points": (
            *billing.extension_points,
            ExtensionPoint(
                FINAL_BILL_POINT,
                Partner,
                absent=Absence.REFUSED,
                asks=(
                    Ask("hold", when="save", writes="locks", shown="nothing"),
                    Ask("lines", when="save", shown="asker:billing.billing_account"),
                    Ask("bill", when="save", writes=True, shown="nothing"),
                    Ask(
                        "still_waiting",
                        when="save",
                        shown="asker:billing.billing_account",
                    ),
                ),
            ),
        ),
        "contributions": (
            Contribution(
                "document_rendering.files_wanted", Partner("billing", _keep_papers)
            ),
            *billing.contributions,
            # payments received, loaded from a file
            *(Contribution(NOTICE_POINT, notice) for notice in _NOTICES.values()),
            Contribution(NOTICE_POINT, _PAY_NOTICE),
            *(Contribution(NOTICE_POINT, n) for n in _PAY_BACK_NOTICES.values()),
            *(Contribution(NOTICE_POINT, n) for n in _TREATMENT_NOTICES),
            Contribution(
                "tax.treatment_ending", Partner("billing", _TreatmentEnding())
            ),
            Contribution(NOTICE_POINT, _BOUNCED_NOTICE),
            Contribution(NOTICE_POINT, _BOUNCED_STAFF_NOTICE),
            Contribution(NOTICE_POINT, _SHORT_NOTICE),
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    _SHORT_NOTICE.code,
                    "More is needed for {what}",
                    "The amount to pay for {what} changed since you paid: its tax, "
                    "or the tax you hold back, is not what it was. {left} is left "
                    "to pay. Add money to your account and it is taken from there.",
                ),
            ),
            *(Contribution(MESSAGE_TEXTS_POINT, text) for text in _TEXTS),
            *(
                Contribution(
                    ACCESS_POINT,
                    IssuedAccess(code, label, f"{right}.read", keeping=keeping),
                )
                for code, label, right, keeping in (
                    ("billing.billing_invoice", "Invoice", "billing.invoice", INVOICES),
                    ("billing.billing_payment", "Payment", "billing.payment", RECEIPTS),
                    (
                        "billing.billing_account",
                        "Billing account",
                        "billing.account",
                        ACCOUNT_PAPERS,
                    ),
                )
            ),
        ),
    },
)
