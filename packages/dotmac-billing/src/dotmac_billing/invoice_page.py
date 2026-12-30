"""Invoices on a page, and credit, goodwill and write-off on an invoice.

Part of billing's pages, beside the billing account it links to. The
buttons run billing's own commands, so each is offered only to who holds its
right. What is open is shown to be confirmed: if it changed, nothing is done.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.dataset_query import among, computed
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Use,
    amount,
    currency,
    existing,
    kept,
    kind,
    link,
    moment,
    none,
    reference,
    shown_to,
    text,
)
from dotmac_kernel.doctype_resource import Paper, resource
from dotmac_kernel.exceptions import DomainError, ForbiddenError
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    FilterSpec,
    ListContext,
    Worked,
)
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import CUSTOMER, RESELLER, LocalizedText
from sqlalchemy import func, select

from dotmac_billing import (
    account_kind,  # noqa: F401  (billing_account)
    approval,
    credit_waits,
    models,
    money_back,
    service,
)
from dotmac_billing.commands import GrantNonCashCredit
from dotmac_billing.contracts import (
    NonCashCreditClassificationV1,
    NonCashCreditPolicyParameterV1,
)
from dotmac_billing.errors import BillingError
from dotmac_billing.money_back import (
    WRITE_OFF_VAT,
    CreditWorked,
    chosen_write_off_vat,
)
from dotmac_billing.money_buttons import (
    _CREDIT_TAX,
    _NO_REGISTER,
    GOES_BACK,
    NUMBERING,
    certificate_not_coming,
    reverse_withheld,
    tax_withheld,
    use_money,
    void,
)
from dotmac_billing.money_commands import (
    BillingPorts,
    CreditInvoice,
    TakeBackWriteOff,
    WriteOffInvoice,
    billing_commands,
)
from dotmac_billing.paper_buttons import PAPERS, PAY_LINK, button, copy_of
from dotmac_billing.portal_payments import INVOICE_ACTS, invoice_note, invoice_pay_to
from dotmac_billing.write_off import WRITE_OFF

_SHOWN = Use.LIST | Use.PAGE | Use.FILE

_OUTSIDERS_SEE = (
    "document_number",
    "document_kind",
    "grand_total",
    "currency",
    "due_at",
    "issued_at",
    "standing",
    "paid",
    "payments",
    "credited",
    "owing",
)

existing(
    models.BillingDocument,
    kind(
        "billing_invoice",
        "Invoice",
        read="billing.invoice.read",
        change="billing.invoice.issue",
        lifecycle=none("Billing's own commands move an invoice."),
        ends=kept("An invoice is voided, credited or written off, never removed."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="document_number",
        no_import="Invoices are issued, not imported.",
        acts=INVOICE_ACTS,
        # a customer and their reseller read their own issued ones, never a draft;
        # only the customer pays
        shown=tuple(
            shown_to(
                audience,
                fields=(
                    (*_OUTSIDERS_SEE, "pay_to", "payment_note")
                    if audience == CUSTOMER
                    else _OUTSIDERS_SEE
                ),
                actions=(
                    tuple(a.code for a in INVOICE_ACTS) if audience == CUSTOMER else ()
                ),
                acting=(
                    {a.code: "pay" for a in INVOICE_ACTS}
                    if audience == CUSTOMER
                    else None
                ),
                follows=(
                    {
                        a.code: "Customers pay and add money in their portal"
                        for a in INVOICE_ACTS
                    }
                    if audience == CUSTOMER
                    else None
                ),
                # named one by one: from the day the customer came to their
                # reseller, or was given the account
                account="id",
                owned_by="billing_account_id" if audience == CUSTOMER else "",
                only={
                    "lifecycle": ("issued",),
                    "document_kind": ("invoice", "credit_note"),
                },
                needs="money" if audience == CUSTOMER else "",
                area="money",
                waits={"owing": ()} if audience == CUSTOMER else None,
            )
            for audience in (CUSTOMER, RESELLER)
        ),
    ),
    document_number=text("Number", 255, uses=_SHOWN | Use.SEARCH),
    billing_account_id=link(
        "billing_account", "Billing account", uses=_SHOWN | Use.FILTER
    ),
    document_kind=text("Kind", 24, uses=_SHOWN | Use.FILTER),
    lifecycle=text("State", 16, uses=_SHOWN | Use.FILTER),
    currency=currency("Currency", uses=_SHOWN),
    grand_total=amount("Total", currency="currency", uses=_SHOWN),
    due_at=moment("Due", uses=_SHOWN),
    issued_at=moment("Issued", uses=_SHOWN),
    ticket_id=reference(
        "Ticket",
        why="The ticket a credit note came from; ticketing may be absent.",
        of="ticketing.ticket",
        of_variant=True,
        uses=Use.PAGE,
    ),
)


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"billing.invoice.{code}", english)


_NOT_POSSIBLE = _word("not_possible", "This is not possible now")
_PREPAID = _word("prepaid", "A prepaid customer owes nothing to write off")
_NOTHING_OPEN = _word("nothing_open", "Nothing is open on this invoice")
_CHANGED = _word("changed", "What is open has changed. Open the form again")
_NO_WRITE_OFF = _word("no_write_off", "There is no write-off to take back")
_REFUSALS = (_NOT_POSSIBLE, _PREPAID, _NOTHING_OPEN, _CHANGED, _NO_WRITE_OFF)
_NO_LINE = _word("no_line", "This invoice has no line with that number")
_TOO_MUCH = _word("too_much", "That is more than is left to credit")
_OVER_OPEN = _word(
    "over_open", "Goodwill can be what is open, or less, while something is open"
)
_NO_APPROVAL_NEEDED: Final = _word("credit.no_approval", "This one needs no approval")
_CREDIT_REFUSALS = (
    _NOT_POSSIBLE,
    _CHANGED,
    _NO_LINE,
    _TOO_MUCH,
    _CREDIT_TAX,
    _NO_REGISTER,
    *approval.WORDS,
)
_ACTS = {"void": "Void", "goodwill": "Goodwill on", "write_off": "Write off"}
#: The right of each thing an approval may be asked for, and its words.
_ACT_RIGHT: Final = {
    "credit": "billing.invoice.credit",
    "void": "billing.invoice.void",
    "goodwill": "billing.goodwill.give",
    "write_off": "billing.invoice.write_off",
}
_ACT_SAID: Final = {
    "credit": "Credit note",
    "void": "Void",
    "goodwill": "Goodwill",
    "write_off": "Write off",
}
#: What each act's own reason box takes.
_REASON_AT_MOST: Final = {"void": 150, "goodwill": 200}
_REASON_TOO_LONG: Final = _word(
    "approval.reason_long", "The reason is too long for this: shorten it"
)


def _may_ask(ctx: ListContext) -> bool:
    return any(ctx.can(right) for right in _ACT_RIGHT.values())


def _asked_acts(ctx: ListContext) -> list[tuple[str, str]]:
    return [(a, _ACT_SAID[a]) for a, right in _ACT_RIGHT.items() if ctx.can(right)]


_GOODWILL = NonCashCreditClassificationV1(
    "goodwill",
    "billing",
    "billing:goodwill",
    "1",
    fingerprint_of({"goodwill": "1"}),
    (NonCashCreditPolicyParameterV1("route", "grant"),),
)
_SAID = {
    "billing.write_off_prepaid": _PREPAID,
    "billing.write_off_nothing_open": _NOTHING_OPEN,
    "billing.credit_exceeds_invoice": _TOO_MUCH,
    "billing.credit_exceeds_line": _TOO_MUCH,
}
_VAT = {"stays": _word("vat_stays", "VAT stays as invoiced")}


def _open_amount(ctx: ListContext, invoice_id: UUID) -> Decimal:
    scope = TenantScope(ctx.tenant_id)
    invoice = service._one(
        ctx.db, scope=scope, model=models.BillingDocument, row_id=invoice_id
    )
    if invoice.lifecycle != "issued":
        return Decimal(0)
    return service._document_outstanding(ctx.db, scope=scope, document=invoice)


def _opening(ctx: ListContext, invoice_id: UUID) -> Mapping[str, Any]:
    return {
        "amount_open": _open_amount(ctx, invoice_id),
        "vat": chosen_write_off_vat(ctx.db, scope=TenantScope(ctx.tenant_id)),
        "why": "",
    }


def _run(ctx: ListContext, name: str, value: Any) -> None:
    # a credit note takes a number, from the module that issues documents
    ports = BillingPorts(numbering=NUMBERING[0]() if NUMBERING else None)
    command = billing_commands(ports)[name]
    try:
        run_command(ctx, command, value, Key("form", ctx.key))
    except ForbiddenError:
        raise ActionForbidden(name.replace(".", "_")) from None
    except BillingError as error:
        raise ActionRefused(_SAID.get(error.code, _NOT_POSSIBLE)) from None
    except DomainError:
        raise ActionRefused(_NOT_POSSIBLE) from None


def _write_off(ctx: ListContext, invoice_id: UUID, values: Mapping[str, Any]) -> None:
    money_back._locked_invoice(ctx.db, TenantScope(ctx.tenant_id), invoice_id)
    opened = _open_amount(ctx, invoice_id)
    if Decimal(str(values["amount_open"])) != opened:
        raise ActionRefused(_CHANGED)
    approval.gate(
        ctx, "write_off", _invoice(ctx, invoice_id), opened, str(values["why"])
    )
    _run(
        ctx,
        "billing.invoice.write_off",
        WriteOffInvoice(
            invoice_id,
            ctx.now,
            f"form:{ctx.key}",
            str(values["why"]),
            str(ctx.actor_id),
        ),
    )


def _take_back(ctx: ListContext, invoice_id: UUID, values: Mapping[str, Any]) -> None:
    grant = models.NonCashCreditGrant
    effect = models.NonCashCreditEffect
    undone = select(effect.grant_id).where(
        effect.tenant_id == ctx.tenant_id,
        effect.effect_kind == "application_reversal",
    )
    found = ctx.db.scalar(
        select(grant.id).where(
            grant.tenant_id == ctx.tenant_id,
            grant.restricted_document_id == invoice_id,
            grant.category == WRITE_OFF,
            grant.id.not_in(undone),
        )
    )
    if found is None:
        raise ActionRefused(_NO_WRITE_OFF)
    _run(
        ctx,
        "billing.write_off.take_back",
        TakeBackWriteOff(
            found,
            ctx.now,
            f"form:{ctx.key}",
            str(values["why"]),
            str(ctx.actor_id),
        ),
    )


def _invoice(ctx: ListContext, invoice_id: UUID) -> Any:
    return service._one(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        model=models.BillingDocument,
        row_id=invoice_id,
    )


def _given(values: Mapping[str, Any], name: str) -> Any:
    value = values.get(name)
    return None if value in (None, "") else value


def _reason(values: Mapping[str, Any]) -> str:
    """Goodwill has no credit note: the ticket is kept with its reason."""
    ticket = str(values.get("ticket") or "").strip()
    why = str(values["why"])
    return f"{why} (ticket {ticket})" if ticket else why


def _line(ctx: ListContext, invoice_id: UUID, number: Any) -> Any:
    row = models.DocumentLine
    found = ctx.db.scalar(
        select(row).where(
            row.tenant_id == ctx.tenant_id,
            row.document_id == invoice_id,
            row.line_number == int(number),
        )
    )
    if found is None:
        raise ActionRefused(_NO_LINE)
    return found


def _credit_asked(
    ctx: ListContext, invoice_id: UUID, values: Mapping[str, Any]
) -> tuple[Any, Any, Decimal, CreditWorked]:
    """The invoice, the line, the total asked for and what it comes to."""
    scope = TenantScope(ctx.tenant_id)
    invoice = _invoice(ctx, invoice_id)
    number = _given(values, "line")
    line = None if number is None else _line(ctx, invoice_id, number)
    asked = _given(values, "amount")
    total = Decimal(
        str(money_back.credit_left(ctx.db, scope, invoice, line))
        if asked is None
        else str(asked)
    )
    if total <= 0:
        raise ActionRefused(_TOO_MUCH)
    try:
        worked = money_back.work_out_credit(
            ctx.db, scope=scope, invoice=invoice, total=total, line=line
        )
    except BillingError as error:
        raise ActionRefused(_SAID.get(error.code, _NOT_POSSIBLE)) from None
    return invoice, line, total, worked


def _answer(invoice: Any, worked: CreditWorked, back: Decimal = Decimal(0)) -> Worked:
    """What the press comes to, as a small table. ``back``: what of the freed
    money another customer paid, and gets back."""
    places = Decimal(1).scaleb(-invoice.minor_units)

    def said(amount: Decimal) -> str:
        return f"{amount.quantize(places):,}"

    return Worked(
        columns=("", invoice.currency),
        rows=(
            ("Without VAT", said(worked.net)),
            ("VAT", said(worked.tax)),
            ("Credit", said(worked.total)),
            ("Left open on the invoice", said(worked.stays_open)),
            ("Kept for the customer", said(worked.on_account - back)),
            *(((GOES_BACK, said(back)),) if back else ()),
        ),
        totals=((f"Credit {invoice.currency}", worked.total),),
    )


def _credit_works(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> Worked:
    invoice, _, _, worked = _credit_asked(ctx, record_id, values)
    back = money_back.back_to_payers(
        ctx.db, TenantScope(ctx.tenant_id), invoice.id, worked.on_account
    )
    return _answer(invoice, worked, back)


def _goodwill_works(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> Worked:
    invoice, _, worked = _goodwill_asked(ctx, record_id, values)
    return _answer(invoice, worked)


def _credit_content(
    ctx: ListContext, invoice: Any, line: Any, total: Decimal, values: Mapping[str, Any]
) -> str:
    """What an approval of a typed credit note covers. The credit notes already
    on the invoice are in it: the same figures a second time ask again."""
    note = models.BillingDocument
    before = ctx.db.scalar(
        select(func.count())
        .select_from(note)
        .where(note.tenant_id == ctx.tenant_id, note.credits_document_id == invoice.id)
    )
    return approval.content(
        invoice.id,
        None if line is None else line.id,
        total,
        values.get("why"),
        _given(values, "ticket"),
        before,
    )


def _credit_needs(ctx: ListContext, invoice: Any, total: Decimal) -> bool:
    """With what was already taken off: a credit in parts counts together."""
    before, _ = approval.taken_off(ctx.db, ctx.tenant_id, invoice.id)
    return approval.needed(
        ctx.db, ctx.tenant_id, approval.CREDIT, total + before, invoice.currency
    )


def _ask_other(
    ctx: ListContext, act: str, invoice_id: UUID, values: Mapping[str, Any]
) -> None:
    """Approval of a void, goodwill or write-off of this invoice."""
    invoice = _invoice(ctx, invoice_id)
    why = str(values.get("why") or "").strip()
    if len(why) > _REASON_AT_MOST.get(act, len(why)):
        raise ActionRefused(_REASON_TOO_LONG)
    if act == "void":
        amount = invoice.grand_total
    elif act == "write_off":
        amount = _open_amount(ctx, invoice_id)
    else:
        asked = _given(values, "amount")
        if asked is None:
            raise ActionRefused(_OVER_OPEN)
        amount = Decimal(str(asked))
    before, _ = approval.taken_off(ctx.db, ctx.tenant_id, invoice_id)
    if not approval.needed(
        ctx.db, ctx.tenant_id, approval.CREDIT, amount + before, invoice.currency
    ):
        raise ActionRefused(_NO_APPROVAL_NEEDED)
    title = (
        f"{_ACTS[act]} {invoice.document_number} by {invoice.currency} "
        f"{amount:,.2f}: {values.get('why') or ''}"
    )
    approval.approvals().submit(
        ctx,
        approval.CREDIT,
        str(invoice_id),
        approval.act_content(ctx.db, ctx.tenant_id, act, invoice, amount, why),
        title[:200],
    )


def _ask_credit(ctx: ListContext, invoice_id: UUID, values: Mapping[str, Any]) -> None:
    act = str(_given(values, "act") or "credit")
    right = _ACT_RIGHT.get(act)
    if right is None or not ctx.can(right):
        raise ActionForbidden("credit_approval")
    if act != "credit":
        _ask_other(ctx, str(act), invoice_id, values)
        return
    invoice, line, total, _ = _credit_asked(ctx, invoice_id, values)
    if not _credit_needs(ctx, invoice, total):
        raise ActionRefused(_NO_APPROVAL_NEEDED)
    title = (
        f"Credit {invoice.document_number} by {invoice.currency} {total:,.2f}: "
        f"{values.get('why') or ''}"
    )
    approval.approvals().submit(
        ctx,
        approval.CREDIT,
        str(invoice_id),
        _credit_content(ctx, invoice, line, total, values),
        title[:200],
    )


def _credit(ctx: ListContext, invoice_id: UUID, values: Mapping[str, Any]) -> None:
    # locked first, so the answer can't move between here and the command
    money_back._locked_invoice(ctx.db, TenantScope(ctx.tenant_id), invoice_id)
    invoice, line, total, _ = _credit_asked(ctx, invoice_id, values)
    confirm_worked()
    if _credit_needs(ctx, invoice, total):
        approval.approvals().cleared(
            ctx,
            approval.CREDIT,
            str(invoice_id),
            _credit_content(ctx, invoice, line, total, values),
        )
    ticket = _given(values, "ticket")
    _run(
        ctx,
        "billing.invoice.credit",
        CreditInvoice(
            invoice_id,
            service._money(total, invoice.currency, invoice.minor_units),
            ctx.now,
            f"form:{ctx.key}",
            str(values["why"]),
            str(ctx.actor_id),
            None if line is None else line.id,
            None if ticket is None else UUID(str(ticket)),
        ),
    )
    if told := PAPERS.get("invoice.credited"):
        note = models.BillingDocument
        made = ctx.db.scalar(
            select(note.id).where(
                note.tenant_id == ctx.tenant_id,
                note.credits_document_id == invoice_id,
                note.issued_at == ctx.now,
            )
        )
        if made is not None:
            told(ctx, made, {})


def _goodwill_asked(
    ctx: ListContext, invoice_id: UUID, values: Mapping[str, Any]
) -> tuple[Any, Decimal, CreditWorked]:
    scope = TenantScope(ctx.tenant_id)
    invoice = _invoice(ctx, invoice_id)
    event = models.DocumentEvent
    voided = select(event.id).where(
        event.tenant_id == ctx.tenant_id,
        event.document_id == invoice_id,
        event.event_kind == "voided",
    )
    if ctx.db.scalar(voided.limit(1)) is not None:
        raise ActionRefused(_NOT_POSSIBLE)
    given = Decimal(str(values["amount"]))
    opened = _open_amount(ctx, invoice_id)
    if given <= 0 or (opened > 0 and given > opened):
        raise ActionRefused(_OVER_OPEN)
    worked = money_back.work_out_goodwill(
        ctx.db, scope=scope, invoice=invoice, amount=given
    )
    return invoice, given, worked


def _goodwill(ctx: ListContext, invoice_id: UUID, values: Mapping[str, Any]) -> None:
    """Credit that is not money and takes no VAT back. While something is open
    on the invoice it is put on it; on a settled invoice it stays with the
    customer for what comes next."""
    money_back._locked_invoice(ctx.db, TenantScope(ctx.tenant_id), invoice_id)
    invoice, given, worked = _goodwill_asked(ctx, invoice_id, values)
    confirm_worked()
    approval.gate(ctx, "goodwill", invoice, given, str(values["why"]))
    # something of it goes on the invoice
    on_invoice = worked.on_account < given
    source = f"form:{ctx.key}"
    _run(
        ctx,
        "billing.goodwill.give",
        GrantNonCashCredit(
            TenantScope(ctx.tenant_id),
            invoice.billing_account_id,
            service._money(given, invoice.currency, invoice.minor_units),
            _GOODWILL,
            source,
            "billing.goodwill",
            # which invoice it is for, also where it isn't tied to it
            f"invoice:{invoice.id}:{source}",
            "1",
            str(ctx.actor_id),
            _reason(values),
            ctx.now,
            restricted_document_id=invoice.id if on_invoice else None,
            apply_on_issue=on_invoice,
        ),
    )


def _issued(record: Mapping[str, Any]) -> bool:
    return record.get("lifecycle") == "issued"


def _posted_invoice(record: Mapping[str, Any]) -> bool:
    return (
        record.get("document_kind") == "invoice" and record.get("lifecycle") == "issued"
    )


_WHY = ActionField("why", _word("why", "Reason"), "textarea", required=True)


def _figures(figure: str) -> Any:
    """One figure of each invoice on a page, as billing works it out now."""

    def read(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
        document = models.BillingDocument
        event = models.DocumentEvent
        rows = db.scalars(
            select(document).where(
                document.tenant_id == scope.tenant_id,
                document.id.in_(ids),
                document.document_kind == "invoice",
                document.lifecycle == "issued",
            )
        ).all()
        void = set(
            db.scalars(
                select(event.document_id).where(
                    event.tenant_id == scope.tenant_id,
                    event.document_id.in_(ids),
                    event.event_kind == "voided",
                )
            )
        )
        out: dict[Any, str] = {}
        for row in rows:
            if figure == "standing":
                out[row.id] = "Void" if row.id in void else ""
                if row.id not in void and credit_waits.waiting_amount(
                    db, scope.tenant_id, row.id
                ):
                    out[row.id] = "Credit note waits for tax"
                continue
            if row.id in void:
                continue
            if figure == "payments":
                out[row.id] = _put_on(db, scope, row)
                continue
            try:
                value = _figure(db, scope, row, figure)
            except BillingError:
                continue
            places = Decimal(1).scaleb(-row.minor_units)
            out[row.id] = f"{value.quantize(places):,}"
        return out

    return read


def _put_on(db: Any, scope: Any, invoice: Any) -> str:
    """Each payment put on the invoice and taken off it, by its day."""
    allocation = models.AllocationEffect
    places = Decimal(1).scaleb(-invoice.minor_units)
    rows = db.execute(
        select(allocation.created_at, allocation.amount_delta)
        .where(
            allocation.tenant_id == scope.tenant_id,
            allocation.document_id == invoice.id,
        )
        .order_by(allocation.created_at, allocation.id)
    )
    return "; ".join(
        f"{company_day(db, scope.tenant_id, at):%Y-%m-%d} {value.quantize(places):,}"
        for at, value in rows
    )


def _figure(db: Any, scope: Any, invoice: Any, figure: str) -> Decimal:
    if figure == "owing":
        owing = service._document_outstanding(db, scope=scope, document=invoice)
        waiting = credit_waits.waiting_amount(db, scope.tenant_id, invoice.id)
        return max(owing - waiting, Decimal(0))
    if figure == "credited":
        return money_back._credited(db, scope, invoice.id)[0]
    allocation = models.AllocationEffect
    return Decimal(
        db.scalar(
            select(func.coalesce(func.sum(allocation.amount_delta), 0)).where(
                allocation.tenant_id == scope.tenant_id,
                allocation.document_id == invoice.id,
            )
        )
    )


def _of_customer(scope: Any, value: str) -> Any:
    """The documents on this customer's billing accounts."""
    account = models.BillingAccount
    document = models.BillingDocument
    return select(document.id).where(
        document.tenant_id == scope.tenant_id,
        document.billing_account_id.in_(
            select(account.id).where(
                account.tenant_id == scope.tenant_id,
                account.customer_id == UUID(value),
            )
        ),
    )


INVOICE = resource(
    models.BillingDocument,
    saved_filters=(among("customer_id", _of_customer),),
    filter_words=(
        FilterSpec("customer_id", _word("customer", "Customer"), common=False),
    ),
    changes=False,
    computed=(
        *(
            computed(name, label, _figures(name))
            for name, label in (
                ("standing", "Standing"),
                ("paid", "Paid"),
                ("payments", "Payments"),
                ("credited", "Credited"),
                ("owing", "Still to pay"),
            )
        ),
        computed("pay_to", "Transfer to", invoice_pay_to),
        computed("payment_note", "Payment", invoice_note),
    ),
    papers=(
        Paper(
            "download",
            _word("download", "Download PDF"),
            "billing.invoice.issue",
            copy_of("invoice"),
            applies_to=_issued,
            audiences=(CUSTOMER, RESELLER),
        ),
    ),
    actions=(
        button(
            "pdf",
            "invoice.pdf",
            "Make PDF",
            confirm="Make the PDF of this document?",
            applies_to=_issued,
        ),
        button(
            "send",
            "invoice.send",
            "Send",
            confirm="Send this to the customer?",
            applies_to=_issued,
            bulk=True,
        ),
        button(
            "pay_link",
            "invoice.pay_link",
            "Send pay link",
            confirm="Send the customer a link to pay this? An earlier link ends.",
            applies_to=_issued,
            right="billing.pay_link.make",
            when=lambda: bool(PAY_LINK),
        ),
        button(
            "end_pay_link",
            "invoice.end_pay_link",
            "Withdraw pay link",
            confirm="Withdraw the pay link of this invoice?",
            applies_to=_issued,
            right="billing.pay_link.make",
            when=lambda: bool(PAY_LINK),
        ),
        use_money(_posted_invoice),
        void(_issued),
        tax_withheld(_posted_invoice),
        certificate_not_coming(_posted_invoice),
        reverse_withheld(_posted_invoice),
        action(
            "credit",
            _word("credit", "Credit"),
            "billing.invoice.credit",
            _credit,
            ask=(
                ActionField(
                    "line",
                    _word("line", "Line number (empty: the whole invoice)"),
                    value_type="integer",
                ),
                ActionField(
                    "amount",
                    _word("amount", "Amount with VAT (empty: all that is left)"),
                    value_type="decimal",
                    decimals=6,
                ),
                ActionField(
                    "ticket", _word("ticket", "Ticket"), "record", record="ticket"
                ),
                ActionField(
                    "why",
                    _word("credit.why", "Reason (printed on the credit note)"),
                    "textarea",
                    required=True,
                ),
            ),
            works_out=_credit_works,
            applies_to=_posted_invoice,
            unavailable=_NOT_POSSIBLE,
            refusals=_CREDIT_REFUSALS,
            confirm=_word("credit.confirm", "Credit this invoice?"),
        ),
        action(
            "credit_approval",
            _word("credit_approval", "Ask approval for a credit"),
            "billing.invoice.read",
            _ask_credit,
            ask=(
                ActionField(
                    "act",
                    _word("approval.act", "For (empty: a credit note)"),
                    "select",
                    options=_asked_acts,
                ),
                ActionField(
                    "line",
                    _word("line", "Line number (empty: the whole invoice)"),
                    value_type="integer",
                ),
                ActionField(
                    "amount",
                    _word("amount", "Amount with VAT (empty: all that is left)"),
                    value_type="decimal",
                    decimals=6,
                ),
                ActionField(
                    "ticket", _word("ticket", "Ticket"), "record", record="ticket"
                ),
                ActionField(
                    "why",
                    _word("credit.why", "Reason (printed on the credit note)"),
                    "textarea",
                    required=True,
                ),
            ),
            applies_to=_posted_invoice,
            unavailable=_NOT_POSSIBLE,
            refusals=(*_CREDIT_REFUSALS, _NO_APPROVAL_NEEDED, _REASON_TOO_LONG),
            when=_may_ask,
            confirm=_word(
                "credit_approval.confirm", "Ask for approval of this credit?"
            ),
        ),
        action(
            "goodwill",
            _word("goodwill", "Goodwill"),
            "billing.goodwill.give",
            _goodwill,
            ask=(
                ActionField(
                    "amount",
                    _word("goodwill.amount", "Amount"),
                    required=True,
                    value_type="decimal",
                    decimals=6,
                ),
                ActionField("ticket", _word("ticket", "Ticket"), max_length=40),
                ActionField(
                    "why",
                    _word("why", "Reason"),
                    "textarea",
                    required=True,
                    max_length=200,
                ),
            ),
            works_out=_goodwill_works,
            applies_to=_posted_invoice,
            unavailable=_NOT_POSSIBLE,
            refusals=(_NOT_POSSIBLE, _CHANGED, _OVER_OPEN, *approval.WORDS),
            confirm=_word("goodwill.confirm", "Give this goodwill?"),
        ),
        action(
            "write_off",
            _word("write_off", "Write off"),
            "billing.invoice.write_off",
            _write_off,
            ask=(
                ActionField(
                    "amount_open",
                    _word("amount_open", "Amount open"),
                    required=True,
                    value_type="decimal",
                    decimals=6,
                ),
                ActionField(
                    "vat",
                    _word("vat", WRITE_OFF_VAT.label),
                    "select",
                    required=True,
                    options=tuple(_VAT.items()),
                ),
                _WHY,
            ),
            now=_opening,
            applies_to=_posted_invoice,
            unavailable=_NOT_POSSIBLE,
            refusals=_REFUSALS,
            tone="negative",
            confirm=_word("write_off.confirm", "Write off this invoice?"),
        ),
        action(
            "take_write_off_back",
            _word("take_back", "Take write-off back"),
            "billing.write_off.take_back",
            _take_back,
            ask=(_WHY,),
            applies_to=_posted_invoice,
            unavailable=_NOT_POSSIBLE,
            refusals=_REFUSALS,
        ),
    ),
)

__all__ = ["INVOICE"]
