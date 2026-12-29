"""Sales composed with billing: an order's deposits and refunds.

``module`` here is ``dotmac_sales.manifest.module`` and the order's money. An app
with billing and money-flows composes this one. Every step goes by money-flows'
front door, in one save, under the person's own billing rights; this module
books nothing itself.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final
from uuid import NAMESPACE_URL, UUID, uuid5

from dotmac_billing import (
    AcceptSettlementV2,
    BillingError,
    BillingPorts,
    DocumentsRefused,
    DueDateBasisStatus,
    ReceivableExposureV2,
    RecordAccountTermsV1,
    ReopenAccount,
    SettlementFundingLane,
    account_is_closed,
    banks_offered,
    billing_commands,
    contract_type_at,
    create_billing_account,
    credited_total,
    free_money,
    get_billed_charge,
    get_document_exposure,
    money_of_sale,
    money_on_invoice,
    obstacles,
    record_account_terms,
    said_bank,
    tax_on,
    used_value,
)
from dotmac_billing.models import BillingAccount
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import running_job
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ContributionError,
    EventHandlerSpec,
    ExtensionPoint,
    Follower,
    Partner,
    active_contributions,
    held_by,
)
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.display import company_day, load_display
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Use,
    choice,
    existing,
    kept,
    kind,
    link,
    none,
    quantity,
    reference,
    text,
)
from dotmac_kernel.doctype import currency as currency_field
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.jobs import JobOutcome, JobSpec
from dotmac_kernel.lists import (
    STAFF,
    ActionField,
    ActionRefused,
    FilterSpec,
    ListContext,
    SaidRefusal,
)
from dotmac_kernel.modules import LinkRef, ModuleManifest, ModulePlane
from dotmac_kernel.money import Money, currency
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.settings_pages import SettingsField
from dotmac_kernel.settings_resolver import register_specs, resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_money_flows import (
    CHARGE_SOURCES_POINT,
    ChargeSource,
    ChargeV1,
    FundedChargeRefused,
    LineShare,
    OrderOwed,
    RatedChargeKeyV1,
    accounts_of,
    ask_for_charges,
    bind_order_facts,
    charge_state,
    drawn_onto,
    needs_period,
    order_pay_purpose,
    queue_release,
    refund_order,
    take_order_deposit,
)
from sqlalchemy import func, or_, select

from dotmac_sales import (
    definitions,
    paid,
    service,
)
from dotmac_sales.handover import (
    LINE_CANCELLED_EVENT,
    ORDER_CANCELLED_EVENT,
    billed_first,
    billed_said,
    bills_itself,
    left_total,
    net,
)
from dotmac_sales.intake import ALL_RESOURCES
from dotmac_sales.manifest import DECLARED
from dotmac_sales.models import OrderPayment, Quote, SalesOrder, SalesOrderLine
from dotmac_sales.paid import _alone, deposited, in_hand, not_served, required, unknown
from dotmac_sales.settings import ORDER_PAY_LINK, ORDER_TAX_CATEGORY

__all__ = ["DECLARED_WITH_MONEY", "PAYMENT", "module"]

_CHANGE: Final = "sales.order_payment.change"
_CENT: Final = Decimal("0.01")
_ZERO: Final = Decimal("0.00")
#: How a person's own entry is evidenced. Money-flows accepts it only where the
#: organisation's settle policy lists it; by default it does not.
_BY_HAND: Final = "MANUAL"

_NOT_OPEN: Final = T("sales.pay.not_open", "This order is not open")
_AMOUNT: Final = T("sales.pay.amount", "Give an amount above zero")
_RECEIPT: Final = T(
    "sales.pay.receipt", "Give the receipt reference, not used for this before"
)
_ACCOUNT: Final = T(
    "sales.pay.account",
    "The customer needs one billing account in the order's currency",
)
_DEPOSIT: Final = T("sales.pay.deposit", "Choose a deposit of this order")
_INVOICE: Final = T("sales.pay.invoice", "No invoice of this order takes this amount")
_NOTHING: Final = T("sales.pay.nothing", "There is nothing on this order to invoice")
_ONCE_MORE: Final = T(
    "sales.pay.total",
    "Billing's tax gives another total than was agreed; invoice it in Billing",
)
_REASON: Final = T("sales.pay.reason", "Give the reason")
_BY_ITSELF: Final = T(
    "sales.pay.by_itself", "The order's money pays its invoices by itself"
)
_LEFT: Final = T(
    "sales.pay.left", "A deposit can't be more than what is left of the order"
)
_REFUSALS: Final = (
    _BY_ITSELF,
    _LEFT,
    _NOT_OPEN,
    _AMOUNT,
    _RECEIPT,
    _ACCOUNT,
    _DEPOSIT,
    _INVOICE,
    _REASON,
)
SOURCE_KIND: Final = "sales_order_line"


class Step(StrEnum):
    DEPOSIT = "deposit"
    USE = "use"
    REFUND = "refund"


existing(
    OrderPayment,
    kind(
        "order_payment",
        "Order payment",
        read="sales.order_payment.read",
        change=_CHANGE,
        lifecycle=none("an entry is never changed; a refund is a new one"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="step",
        no_import="each row moves money, by its own form",
        no_own_fields="a payment",
        ends=kept("Money asked of billing for an order."),
    ),
    forms=True,
    order_id=link("order", "Sales order", uses=Use.LIST | Use.CREATE | Use.FILTER),
    step=choice("Step", Step, uses=Use.LIST | Use.CREATE | Use.FILTER),
    amount=quantity("Amount", uses=Use.LIST | Use.CREATE),
    currency=currency_field("Currency", uses=Use.LIST),
    deposit_id=link("order_payment", "Deposit", uses=Use.LIST | Use.CREATE),
    settlement_ref=reference("Payment", why="billing's settlement", uses=Use.PAGE),
    invoice_ref=reference("Invoice", why="billing's invoice", uses=Use.PAGE),
    received_reference=text(
        "Receipt reference", 120, uses=Use.LIST | Use.CREATE | Use.SEARCH
    ),
    refund_reason=text("Why given back", 500, uses=Use.PAGE | Use.CREATE),
)


def _standing(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    """What billing says of each row's order now, asked once per order."""
    rows = db.execute(
        select(OrderPayment.id, OrderPayment.order_id, OrderPayment.currency).where(
            OrderPayment.tenant_id == scope.tenant_id, OrderPayment.id.in_(ids)
        )
    ).all()
    said: dict[tuple[UUID, str], str] = {}
    out = {}
    for row_id, order_id, code in rows:
        if (order_id, code) not in said:
            order = db.get(SalesOrder, order_id)
            money = of_order(db, scope.tenant_id, order)
            said[order_id, code] = (
                "can't be told apart: an invoice carries something else too"
                if money is None
                else (
                    f"invoiced {money['invoiced']}, received {money['received']} {code}"
                )
            )
        out[row_id] = said[order_id, code]
    return out


def _accounts_of_order(db: Any, tenant_id: UUID, order: SalesOrder) -> list[UUID]:
    """The customer's billing accounts in the order's currency, closed or not."""
    if order.customer_ref is None:
        return []
    return [
        account_id
        for account_id, code in accounts_of(db, tenant_id, order.customer_ref)
        if code == order.currency
    ]


def order_account(db: Any, tenant_id: UUID, order: SalesOrder) -> UUID | None:
    """The one the order was paid or agreed on while it is open; else the only
    open one. A closed account doesn't count."""
    open_ones = [
        one
        for one in _accounts_of_order(db, tenant_id, order)
        if not account_is_closed(db, tenant_id, one)
    ]
    if order.billing_account_id in open_ones:
        return order.billing_account_id
    return open_ones[0] if len(open_ones) == 1 else None


def _keep_account(db: Any, tenant_id: UUID, order: SalesOrder) -> UUID | None:
    found = order_account(db, tenant_id, order)
    if found is not None and order.billing_account_id != found:
        order.billing_account_id = found
    return found


def _billing_account(ctx: ListContext, order: SalesOrder) -> UUID:
    found = _keep_account(ctx.db, ctx.tenant_id, order)
    if found is not None:
        return found
    held = _accounts_of_order(ctx.db, ctx.tenant_id, order)
    if held and all(account_is_closed(ctx.db, ctx.tenant_id, one) for one in held):
        raise SaidRefusal("The billing account is closed: reopen it.")
    raise ActionRefused(_ACCOUNT)


def _deposit(ctx: ListContext, order: SalesOrder, row_id: object) -> OrderPayment:
    row = None if row_id is None else ctx.db.get(OrderPayment, row_id)
    if (
        row is None
        or row.tenant_id != ctx.tenant_id
        or row.order_id != order.id
        or row.step != Step.DEPOSIT
    ):
        raise ActionRefused(_DEPOSIT)
    return row


def _charge_key(line: SalesOrderLine) -> RatedChargeKeyV1:
    return RatedChargeKeyV1("sales", SOURCE_KIND, str(line.id), "1")


def _chargeable(db: Any, tenant_id: UUID, order: SalesOrder) -> list[SalesOrderLine]:
    return [
        line
        for line in order.lines
        if line.status != "cancelled"
        and net(line) > 0
        and not bills_itself(db, tenant_id, line)
    ]


def _read_charge(db: Any, tenant_id: UUID, key: RatedChargeKeyV1) -> ChargeV1 | None:
    """The charge of one order line as it is now; None: no longer asked."""
    line = db.get(SalesOrderLine, UUID(key.source_fact_id))
    if line is None or line.tenant_id != tenant_id or line.status == "cancelled":
        return None
    order = db.get(SalesOrder, line.order_id)
    if order.status != "confirmed" or order.customer_ref is None:
        return None
    account_id = order_account(db, tenant_id, order)
    if account_id is None:
        return None
    due = order.created_at
    return ChargeV1(
        key=_charge_key(line),
        billing_account_id=account_id,
        kind="one_off",
        description=line.description,
        price=Money.of(net(line), currency(order.currency)),
        price_includes_tax=False,
        tax_category=str(resolve(db, ORDER_TAX_CATEGORY, tenant_id=tenant_id) or ""),
        due_at=due if due.tzinfo else due.replace(tzinfo=UTC),
        starts_at=None,
        ends_at=None,
        service_ref=None,
        contract_line_ref=str(line.id),
        contract_version="1",
        price_version_id=f"order:{line.id}",
        agreed_total=Money.of(line.amount, currency(order.currency)),
        sale_line=line.id,
    )


CHARGE_SOURCE: Final = ChargeSource(SOURCE_KIND, _read_charge)


def _tax_of(
    db: Any,
    tenant_id: UUID,
    price: Decimal,
    code: str,
    day: date,
    customer_id: UUID | None,
) -> Decimal | None:
    """The VAT on ``price`` as an invoice of ``day`` would say it, the
    customer's own tax treatment applied. None: tax isn't set up to say."""
    category = str(resolve(db, ORDER_TAX_CATEGORY, tenant_id=tenant_id) or "")
    if price <= 0:
        return Decimal("0.00")
    if not category:
        return None
    try:
        _, tax, _ = tax_on(
            db,
            tenant_id=tenant_id,
            category=category,
            amount=Money.of(price, currency(code)),
            price_includes_tax=False,
            day=day,
            customer_id=customer_id,
        )
    except DocumentsRefused as refused:
        if refused.code == "tax_treatment":
            # never the ordinary tax in silence
            raise ActionRefused(definitions.TAX_TREATMENT) from None
        return None
    return tax.amount


def _tax_changes(
    db: Any, tenant_id: UUID, order: SalesOrder, day: date
) -> list[tuple[SalesOrderLine, Decimal]]:
    changed = []
    for line in _chargeable(db, tenant_id, order):
        # a charge still waiting for money takes the new tax; only an invoice
        # keeps the old
        if _line_invoiced(db, tenant_id, line):
            continue
        tax = _tax_of(db, tenant_id, net(line), order.currency, day, order.customer_ref)
        if tax is not None and tax != line.tax_amount:
            changed.append((line, tax))
    return changed


def _line_invoiced(db: Any, tenant_id: UUID, line: SalesOrderLine) -> bool:
    held = charge_state(db, tenant_id, _charge_key(line))
    return held is not None and held.invoice_id is not None


def _check_tax(db: Any, ctx: ListContext, order: SalesOrder) -> bool:
    """A lower VAT is written by itself, kept in the history and told to the
    customer. A higher one, or a treatment that can't be applied, waits for a
    person: nothing raises a total by itself. Says whether it wrote."""
    if order.status not in ("waiting_payment", "confirmed"):
        return False
    lines = _chargeable(db, ctx.tenant_id, order)
    if lines and all(_line_invoiced(db, ctx.tenant_id, line) for line in lines):
        # an invoice keeps its tax: not asked again. A line only goes from open to
        # cancelled, so none can come back and need checking
        order.tax_waits = "invoiced"
        return False
    day = company_day(db, ctx.tenant_id, ctx.now)
    try:
        changes = _tax_changes(db, ctx.tenant_id, order, day)
    except ActionRefused:
        order.tax_waits = "treatment"
        return False
    if not changes or any(tax > line.tax_amount for line, tax in changes):
        order.tax_waits = "raised" if changes else None
        return False
    before = {"vat": str(order.tax_total), "total": str(order.total)}
    definitions.write_tax(order, changes)
    db.flush()
    write_audit_event(
        db,
        tenant_id=ctx.tenant_id,
        actor_type="service",
        actor_id="sales.check_order_tax",
        action="sales.order.tax_lowered",
        entity_type="sales.order",
        entity_id=str(order.id),
        details={
            "old": before,
            "new": {"vat": str(order.tax_total), "total": str(order.total)},
        },
    )
    for tell in definitions.TOTAL_CHANGED:
        tell(db, ctx.tenant_id, order)
    return True


def check_order_tax(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Each open order in a save of its own."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        found = db.scalars(
            select(SalesOrder.id).where(
                SalesOrder.tenant_id == tenant_id,
                SalesOrder.status.in_(("waiting_payment", "confirmed")),
                or_(SalesOrder.tax_waits.is_(None), SalesOrder.tax_waits != "invoiced"),
            )
        ).all()
    ran = [_alone(sessions, tenant_id, order_id, _check_tax) for order_id in found]
    return JobOutcome(counters={"lowered": ran.count(True), "failed": ran.count(None)})


definitions.TAX_OF[:] = [_tax_of]
definitions.TAX_CHANGES[:] = [_tax_changes]


def _charge(
    ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
) -> None:
    """Every line still to be charged, in one save. Asked twice, billing answers
    what it already holds."""
    order = ctx.db.scalar(
        select(SalesOrder)
        .where(SalesOrder.tenant_id == ctx.tenant_id, SalesOrder.id == record_id)
        .with_for_update()
    )
    if order is None or order.status != "confirmed":
        raise ActionRefused(_NOT_OPEN)
    _billing_account(ctx, order)
    lines = _chargeable(ctx.db, ctx.tenant_id, order)
    if not lines:
        raise ActionRefused(_NOTHING)
    day = company_day(ctx.db, ctx.tenant_id, ctx.now)
    if _tax_changes(ctx.db, ctx.tenant_id, order, day):
        raise ActionRefused(definitions.TAX_CHANGED)
    charges = [_read_charge(ctx.db, ctx.tenant_id, _charge_key(line)) for line in lines]
    answers = ask_for_charges(
        ctx, [charge for charge in charges if charge is not None], values["key"]
    )
    # billing works the tax out itself: an invoice must say what was agreed
    for line, answer in zip(lines, answers, strict=True):
        if answer.invoice_id is None:
            continue
        billed = get_billed_charge(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            source_system="sales",
            source_kind=SOURCE_KIND,
            source_fact_id=str(line.id),
            source_fact_version="1",
        )
        agreed = line.amount
        if billed is None or billed.total_amount.amount != agreed:
            raise ActionRefused(_ONCE_MORE)


def _invoices(db: Any, tenant_id: UUID, order: SalesOrder) -> list[tuple[UUID, Any]]:
    """``(invoice, its exposure)`` for the lines invoiced, in line order."""
    out = []
    for line in order.lines:
        answer = charge_state(db, tenant_id, _charge_key(line))
        if answer is not None and answer.invoice_id is not None:
            out.append(
                (
                    answer.invoice_id,
                    get_document_exposure(
                        db,
                        scope=TenantScope(tenant_id),
                        document_id=answer.invoice_id,
                    ),
                )
            )
    return out


def _paid_invoice(ctx: ListContext, order: SalesOrder, amount: Money) -> UUID:
    """The order's newest invoice that ``amount`` has been paid on, to credit."""
    billed_of: dict[UUID, Decimal] = {}
    for line in order.lines:
        billed = get_billed_charge(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            source_system="sales",
            source_kind=SOURCE_KIND,
            source_fact_id=str(line.id),
            source_fact_version="1",
        )
        if billed is not None and billed.invoice_id is not None:
            total = billed_of.get(billed.invoice_id, _ZERO)
            billed_of[billed.invoice_id] = total + billed.total_amount.amount
    for invoice, exposure in reversed(_invoices(ctx.db, ctx.tenant_id, order)):
        open_ = exposure.collectible_receivable.amount
        credited = credited_total(
            ctx.db, scope=TenantScope(ctx.tenant_id), document_id=invoice
        )
        # what was paid on it and still stands (D-707)
        if billed_of.get(invoice, _ZERO) - open_ - credited >= amount.amount:
            return invoice
    for invoice, room in _paid_from_order(ctx, order, set(billed_of)):
        if room >= amount.amount:
            return invoice
    raise ActionRefused(_INVOICE)


def _paid_from_order(
    ctx: ListContext, order: SalesOrder, listed: set[UUID]
) -> list[tuple[UUID, Decimal]]:
    """``(invoice, what may go back)`` for invoices another module made that the
    order's money paid, newest first: never more than that money, never a used
    day, never twice."""
    scope = TenantScope(ctx.tenant_id)
    found = []
    drawn = drawn_onto(ctx.db, scope, order.id)
    for invoice, from_order in reversed(tuple(drawn.items())):
        if invoice in listed:
            continue
        money = sum(
            (
                one.amount.amount
                for one in money_on_invoice(ctx.db, scope=scope, invoice_id=invoice)
            ),
            _ZERO,
        )
        back = ctx.db.scalar(
            select(func.coalesce(func.sum(OrderPayment.amount), 0)).where(
                OrderPayment.tenant_id == ctx.tenant_id,
                OrderPayment.order_id == order.id,
                OrderPayment.step == Step.REFUND.value,
                OrderPayment.invoice_ref == invoice,
            )
        )
        try:
            used = used_value(ctx.db, scope=scope, document_id=invoice, at=ctx.now)
        except BillingError:
            continue  # the used days can't be counted now: nothing goes back
        found.append((invoice, min(from_order - back, money - used)))
    return found


def _owed(db: Any, tenant_id: UUID, order: SalesOrder) -> str:
    """What is still to pay on the order's invoices and the first day it is
    due, as billing holds them. A due day billing has not verified is not said."""
    held = dict(_invoices(db, tenant_id, order))  # lines may share an invoice
    owed, days = Decimal("0"), []
    for exposure in held.values():
        money = exposure.collectible_receivable
        if exposure.financial_state == "resolved" or money.amount <= 0:
            continue
        owed += money.amount
        if isinstance(exposure, ReceivableExposureV2):
            verified = exposure.collection.status == "verified"
            at, basis = exposure.collection.due_at, exposure.collection.due_date_basis
        else:
            verified = True
            at, basis = exposure.due_at, exposure.due_date_basis
        if verified and at and basis.status == DueDateBasisStatus.VERIFIED:
            days.append(company_day(db, tenant_id, at))
    if not owed:
        return ""
    words = f", {owed} {order.currency} to pay"
    if days:
        written = load_display(db, tenant_id).date_format
        words += f", due {min(days).strftime(written)}"
    return words


def _set_aside(db: Any, tenant_id: UUID, order: SalesOrder) -> Decimal:
    """What billing still holds for the order: the deposit rows say what came
    in, not what is left of it."""
    found = money_of_sale(
        db,
        tenant_id,
        sale(order),
        currency=order.currency,
        minor_units=currency(order.currency).minor_units,
    )
    return _ZERO if found is None else found.set_aside.amount


def _said_with_left(db: Any, tenant_id: UUID, order: SalesOrder) -> str:
    """The money's state, and any deposit a cancelled line left too large."""
    words = _said(db, tenant_id, order)
    over = deposited(db, order) - left_total(order)
    if over > 0:
        over = min(over, _set_aside(db, tenant_id, order))
    if over > 0:
        words += f", {over} {order.currency} held above what is left"
    return words


def _said(db: Any, tenant_id: UUID, order: SalesOrder) -> str:
    """Where the order's money stands, from billing alone."""
    if any(
        billed_said(db, tenant_id, line).startswith("Not taken") for line in order.lines
    ):
        return "Open: a line is not taken yet"
    lines = _chargeable(db, tenant_id, order)
    if not lines:
        return "Nothing for this order's invoice"
    answers = [charge_state(db, tenant_id, _charge_key(line)) for line in lines]
    taken = [a for a in answers if a is not None and a.state != "withdrawn"]
    if not taken:
        return "Not invoiced"
    if any(a.state == "waiting" for a in taken):
        return "Waiting for money"
    if len(taken) < len(lines) or any(a.invoice_id is None for a in taken):
        return "Partly invoiced" + _owed(db, tenant_id, order)
    paid = all(
        a.state == "paid"
        or get_document_exposure(
            db, scope=TenantScope(tenant_id), document_id=a.invoice_id
        ).financial_state
        == "resolved"
        for a in taken
    )
    return "Paid" if paid else "Invoiced" + _owed(db, tenant_id, order)


#: Who knows money answers whether what is about to be booked may be money
#: already received: the kernel's ``Partner``, ``ask(db, tenant_id,
#: billing_account_id, amount, on, source_system) -> words``, empty where not.
PAID_TWICE_POINT: Final = "sales.paid_twice"


def _paid_twice(
    db: Any, tenant_id: UUID, account_id: UUID, amount: Money, on: datetime
) -> str:
    """The question to whoever types the deposit."""
    try:
        answerers = active_contributions(PAID_TWICE_POINT)
    except ContributionError:
        return ""
    said = []
    for one in answerers:
        words = one.target.ask(  # type: ignore[attr-defined]
            db, tenant_id, account_id, amount, on, "sales"
        )
        if words:
            said.append(f"{words} {held_by(PAID_TWICE_POINT, one)}".strip())
    return " ".join(said)


def _make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """One step, once: the row's id is in every key billing is given, so the
    same request again is the same money."""
    if ctx.db.get(OrderPayment, record_id) is not None:
        return record_id
    order = ctx.db.scalar(
        select(SalesOrder)
        .where(
            SalesOrder.tenant_id == ctx.tenant_id,
            SalesOrder.id == values.get("order_id"),
        )
        .with_for_update()
    )
    if order is None:
        raise ActionRefused(_NOT_OPEN)
    step = Step(str(values.get("step")))
    # money can still be given back, or used on what is owed, after cancelling
    # the order's money pays its invoices by itself (D-604)
    if step is Step.USE:
        raise ActionRefused(_BY_ITSELF)
    if step is Step.DEPOSIT and order.status not in (
        "waiting_payment",
        "confirmed",
    ):
        raise ActionRefused(_NOT_OPEN)
    typed = values.get("amount")
    if typed is None or typed <= 0:
        raise ActionRefused(_AMOUNT)
    amount = Money.of(typed, currency(order.currency))
    if amount.amount != typed:
        raise ActionRefused(_AMOUNT)
    key = f"sales:order_payment:{record_id}"
    row = OrderPayment(
        id=record_id,
        tenant_id=ctx.tenant_id,
        order_id=order.id,
        step=step.value,
        amount=amount.amount,
        currency=order.currency,
    )
    if step is Step.DEPOSIT:
        if amount.amount > left_total(order) - deposited(ctx.db, order):
            raise ActionRefused(_LEFT)
        receipt = str(values.get("received_reference") or "").strip()
        taken = ctx.db.scalar(
            select(OrderPayment.id).where(
                OrderPayment.tenant_id == ctx.tenant_id,
                OrderPayment.step == Step.DEPOSIT.value,
                OrderPayment.received_reference == receipt,
            )
        )
        if not receipt or taken is not None:
            raise ActionRefused(_RECEIPT)
        row.received_reference = receipt
        try:
            bank = said_bank(
                ctx.db,
                ctx.tenant_id,
                order.currency,
                str(values.get("paid_into") or ""),
            )
        except BillingError as error:
            raise SaidRefusal(error.message) from None
        account_id = _billing_account(ctx, order)
        why = str(values.get("why_another") or "").strip()
        if not why and (
            words := _paid_twice(ctx.db, ctx.tenant_id, account_id, amount, ctx.now)
        ):
            raise ActionRefused(words)
        try:
            row.settlement_ref = take_order_deposit(
                ctx,
                order.id,
                AcceptSettlementV2(
                    TenantScope(ctx.tenant_id),
                    account_id,
                    "sales",
                    receipt,
                    "1",
                    amount,
                    ctx.now,
                    ctx.now,
                    _BY_HAND,
                    SettlementFundingLane.AVAILABLE_CREDIT,
                    another_payment=why,
                    other_money=str(values.get("other_money") or "").strip(),
                    why_after_bounce=str(values.get("why_after_bounce") or "").strip(),
                    cash_destination_ref=bank or None,
                ),
                key,
            )
        except BillingError as error:
            # billing's own refusal of the second one, in its words
            if error.code not in (
                "billing.paid_twice",
                "billing.after_bounce",
                "billing.paid_into_booked",
            ):
                raise
            raise ActionRefused(error.message) from None
    else:
        deposit = _deposit(ctx, order, values.get("deposit_id"))
        row.deposit_id = deposit.id
        row.settlement_ref = deposit.settlement_ref
        if step is Step.REFUND:
            reason = str(values.get("refund_reason") or "").strip()
            if not reason:
                raise ActionRefused(_REASON)
            row.refund_reason = reason
            row.invoice_ref = _paid_invoice(ctx, order, amount)
            refund_order(
                ctx,
                row.invoice_ref,
                deposit.settlement_ref,
                amount,
                reason,
                key,
                order_id=order.id,
            )
    ctx.db.add(row)
    ctx.db.flush()
    return record_id


def _pays_afterwards(db: Any, tenant_id: UUID, order: SalesOrder) -> bool:
    """The customer's account is billed after use, by billing's own terms.
    No account, or no terms: it pays first."""
    account_id = order_account(db, tenant_id, order)
    if account_id is None:
        return False
    try:
        # terms recorded in this same save start a second later: asked a minute
        # on, so a sale just accepted is not taken for one paid ahead
        return needs_period(
            db, tenant_id, account_id, datetime.now(UTC) + timedelta(minutes=1)
        )
    except (FundedChargeRefused, DocumentsRefused):
        return False


def _money_held(db: Any, tenant_id: UUID, order: SalesOrder) -> Decimal | None:
    found = of_order(db, tenant_id, order)
    return None if found is None else found["received"]


paid.PAYS_AFTERWARDS[:] = [_pays_afterwards]
paid.MONEY_HELD[:] = [_money_held]
definitions.supply("order", "charge", _charge)
definitions.MONEY_SAID[:] = [_said_with_left]


def _charged(db: Any, tenant_id: UUID, line: SalesOrderLine) -> bool:
    answer = charge_state(db, tenant_id, _charge_key(line))
    return answer is not None and answer.state != "withdrawn"


def _account_money(db: Any, tenant_id: UUID, order: SalesOrder) -> bool:
    """Unused money on the customer's account that names no order (a bank
    transfer): it may well be for this one."""
    scope = TenantScope(tenant_id)
    found = [
        account_id
        for account_id, code in accounts_of(db, tenant_id, order.customer_ref)
        if code == order.currency
    ]
    # money held for another charge is not there for this order
    return any(
        free_money(db, scope=scope, account_id=account_id) > 0 for account_id in found
    )


def _invoiced(db: Any, tenant_id: UUID, order: SalesOrder) -> bool:
    return any(_charged(db, tenant_id, line) for line in order.lines)


definitions.LINE_CHARGED[:] = [_charged]
paid.INVOICED[:] = [_invoiced]


#: What billing has received for one order: the one place sales asks, by
#: billing's own answer over the order's id and its lines'.
def sale(order: SalesOrder) -> tuple[str, str, list[str]]:
    """Money is set aside under the order; each charge is under its line."""
    return ("sales", str(order.id), [str(line.id) for line in order.lines])


def of_order(db: Any, tenant_id: UUID, order: SalesOrder) -> dict[str, Decimal] | None:
    """``invoiced`` (less credits) and ``received`` (paid on the invoices and
    set aside) in the order's currency. None: an invoice also carries something
    else, so it can't be told apart."""
    found = money_of_sale(
        db,
        tenant_id,
        sale(order),
        currency=order.currency,
        minor_units=currency(order.currency).minor_units,
    )
    if found is None:
        return None
    return {
        "invoiced": found.charged.amount - found.returned.amount,
        "received": found.paid.amount + found.set_aside.amount,
    }


# Sales' answers to money-flows' pay link for an order. Sales only keeps what
# billing booked: the order is confirmed later, by ``dotmac_sales.paid``. Every
# answer bears being told twice.


def _order(db: Any, tenant_id: UUID, order_id: UUID) -> SalesOrder | None:
    return db.scalar(
        select(SalesOrder)
        .where(SalesOrder.tenant_id == tenant_id, SalesOrder.id == order_id)
        .with_for_update()
    )


#: ``(db, tenant_id, customer_id) -> addresses``: given by the pay link.
PAYER_ADDRESSES: Final[list[Callable[..., tuple[str, ...]]]] = []


def _link_owed(db: Any, tenant_id: UUID, order_id: UUID) -> OrderOwed | None:
    """What must still arrive. None where there is no order or no one account
    of its customer in its currency."""
    order = _order(db, tenant_id, order_id)
    if order is None or order.customer_ref is None or not_served(db, order):
        return None
    account_id = order_account(db, tenant_id, order)
    if account_id is None or unknown(db, order):
        return None
    owing = max(required(db, order) - in_hand(db, order), Decimal("0"))
    return OrderOwed(
        # else every payment by the link counts as another person's
        payer_addresses=tuple(
            address
            for of in PAYER_ADDRESSES
            for address in of(db, tenant_id, order.customer_ref)
        ),
        number=str(order.number),
        billing_account_id=account_id,
        owing=Money.of(owing, currency(order.currency)),
        waiting=order.status == "waiting_payment" and owing > 0,
    )


def _rows(db: Any, tenant_id: UUID, *where: Any) -> list[OrderPayment]:
    return list(
        db.scalars(
            select(OrderPayment).where(OrderPayment.tenant_id == tenant_id, *where)
        )
    )


def _deposit_of(
    db: Any, tenant_id: UUID, order_id: UUID, settlement_id: UUID
) -> OrderPayment | None:
    """The deposit this money is, however it came in: by the link or by hand."""
    found = _rows(
        db,
        tenant_id,
        OrderPayment.order_id == order_id,
        OrderPayment.settlement_ref == settlement_id,
        OrderPayment.step == "deposit",
    )
    return found[0] if found else None


def _link_paid(
    db: Any,
    tenant_id: UUID,
    order_id: UUID,
    settlement_id: UUID,
    set_aside: Money,
) -> None:
    """Booked and set aside for the order: keep its deposit row, once."""
    order = _order(db, tenant_id, order_id)
    if order is None or _deposit_of(db, tenant_id, order_id, settlement_id):
        return
    _keep_account(db, tenant_id, order)
    db.add(
        OrderPayment(
            id=uuid5(NAMESPACE_URL, f"sales:link:{order_id}:{settlement_id}"),
            tenant_id=tenant_id,
            order_id=order_id,
            step="deposit",
            amount=set_aside.amount,
            currency=set_aside.currency.code,
            settlement_ref=settlement_id,
            received_reference=f"link:{settlement_id}",
        )
    )
    db.flush()


def _link_taken_back(
    db: Any,
    tenant_id: UUID,
    order_id: UUID,
    settlement_id: UUID,
    amount: Money,
    booking_id: UUID | None = None,
) -> None:
    """The money did not stay, by link or by hand. The deposits go down, once
    for each booking of a taking back (without its id, once for each amount),
    never below what is left of that deposit."""
    order = _order(db, tenant_id, order_id)
    deposit = _deposit_of(db, tenant_id, order_id, settlement_id)
    if order is None or deposit is None:
        return
    row_id = uuid5(deposit.id, f"back:{booking_id or amount.amount}")
    refunds = _rows(
        db,
        tenant_id,
        OrderPayment.deposit_id == deposit.id,
        OrderPayment.step == "refund",
    )
    left = deposit.amount - sum((row.amount for row in refunds), Decimal("0"))
    back = min(amount.amount, left)
    if back <= 0 or any(row.id == row_id for row in refunds):
        return
    db.add(
        OrderPayment(
            id=row_id,
            tenant_id=tenant_id,
            order_id=order_id,
            step="refund",
            amount=back,
            currency=amount.currency.code,
            deposit_id=deposit.id,
            settlement_ref=settlement_id,
            refund_reason="Payment taken back",
            received_reference=f"back:{settlement_id}",
        )
    )
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="system",
        actor_id=None,
        action="sales.order.payment_taken_back",
        entity_type="sales.order",
        entity_id=str(order_id),
        details={"amount": str(back)},
    )
    db.flush()


def _order_of_line(db: Any, tenant_id: UUID, line_id: UUID) -> UUID | None:
    return db.scalar(
        select(SalesOrderLine.order_id).where(
            SalesOrderLine.tenant_id == tenant_id, SalesOrderLine.id == line_id
        )
    )


def _order_by_number(db: Any, tenant_id: UUID, number: str) -> UUID | None:
    return db.scalar(
        select(SalesOrder.id).where(
            SalesOrder.tenant_id == tenant_id,
            func.lower(SalesOrder.number) == number.lower(),
        )
    )


def _line_billed(db: Any, tenant_id: UUID, line: SalesOrderLine) -> bool:
    """Its first bill is made, or it asks for nothing."""
    if bills_itself(db, tenant_id, line):
        return billed_first(db, tenant_id, line)
    if net(line) <= 0:
        return True
    answer = charge_state(db, tenant_id, _charge_key(line))
    return answer is not None and answer.invoice_id is not None


def _draws_no_more(db: Any, tenant_id: UUID, order_id: UUID) -> bool:
    order = _order(db, tenant_id, order_id)
    if order is None:
        return False
    return order.status == "cancelled" or all(
        _line_billed(db, tenant_id, line)
        for line in order.lines
        if line.status != "cancelled"
    )


def release_order_money(event: Any, db: Any) -> None:
    """An order or a line of it was cancelled: looked at by the job, so nobody
    in sales needs a billing right."""
    queue_release(
        db, event.tenant_id, UUID(str(event.payload["order_id"])), str(event.event_id)
    )


def _shares(db: Any, tenant_id: UUID, order_id: UUID) -> tuple[LineShare, ...]:
    """Each line's part of the order's money is its price; a service line not
    billed yet has its part kept for it."""
    order = _order(db, tenant_id, order_id)
    if order is None:
        return ()
    return tuple(
        LineShare(
            line.id,
            line.amount,
            bills_itself(db, tenant_id, line) and not billed_first(db, tenant_id, line),
        )
        for line in order.lines
        if line.status != "cancelled"
    )


class _OrderPay:
    order_of_line = staticmethod(_order_of_line)
    shares = staticmethod(_shares)
    draws_no_more = staticmethod(_draws_no_more)
    order_by_number = staticmethod(_order_by_number)
    owed = staticmethod(_link_owed)
    paid = staticmethod(_link_paid)
    taken_back = staticmethod(_link_taken_back)


bind_order_facts(_OrderPay())
#: The pay link on an order; the link ``pay_link.py`` declares it.
ORDER_PAY: Final = order_pay_purpose("sales_pay_link.pay_order", "order")


def _accounts_held(db: Any, tenant_id: UUID, customer_id: UUID, code: str) -> int:
    return db.scalar(
        select(func.count())
        .select_from(BillingAccount)
        .where(
            BillingAccount.tenant_id == tenant_id,
            BillingAccount.customer_id == customer_id,
            BillingAccount.currency == code,
        )
    )


#: All a sale may write itself. Service before paying is credit: it comes from
#: billing's own default terms and nowhere else.
_SALE_WRITES = "prepaid"


def _closed(db: Any, tenant_id: UUID, customer_id: UUID, code: str) -> list[UUID]:
    """The accounts in that currency, where every one of them is closed."""
    held = [
        account_id
        for account_id, held_code in accounts_of(db, tenant_id, customer_id)
        if held_code == code
    ]
    if all(account_is_closed(db, tenant_id, one) for one in held):
        return held
    return []


def _account_says(db: Any, tenant_id: UUID, customer_id: UUID | None, code: str) -> str:
    """``"used"``, ``"several"``, ``"closed"`` or ``"new"`` for a sale in that
    currency."""
    held = (
        0 if customer_id is None else _accounts_held(db, tenant_id, customer_id, code)
    )
    if not held:
        return "new"
    if _closed(db, tenant_id, customer_id, code):
        return "closed"
    return "used" if held == 1 else "several"


_REOPEN: Final = "billing.account.reopen"


def _come_back(ctx: ListContext, closed: list[UUID]) -> str:
    """A customer is back. Their account is reopened by billing's own command
    where nothing is left on it and whoever accepted may reopen one; else the
    answer says why it stays closed."""
    if len(closed) != 1:
        return "they have several closed accounts"
    account = ctx.db.get(BillingAccount, closed[0])
    if found := obstacles(ctx.db, ctx.tenant_id, account):
        return "; ".join(found)
    # a customer's own acceptance holds no right of billing's and gets none
    if ctx.audience != STAFF or not ctx.can(_REOPEN):
        return "whoever accepted may not reopen an account"
    ports = BillingPorts(numbering=None, confirmation_evidence=frozenset())
    try:
        run_command(
            ctx,
            billing_commands(ports)[_REOPEN],
            ReopenAccount(account.id, "the customer accepted a quote"),
            # per press: closed again the same day is reopened again
            Key("form", f"sales:reopen:{account.id}:{ctx.key or account.closed_on}"),
        )
    except (BillingError, ForbiddenError) as error:
        return str(error)
    return ""


def _open_account(ctx: ListContext, customer_id: UUID, code: str) -> str:
    """Opened where there is none; a closed one is reopened where that may be.
    Answers why a closed one stays closed, else nothing: the sale goes on."""
    db, tenant_id = ctx.db, ctx.tenant_id
    if _accounts_held(db, tenant_id, customer_id, code):
        closed = _closed(db, tenant_id, customer_id, code)
        return _come_back(ctx, closed) if closed else ""
    scope = TenantScope(tenant_id)
    account = create_billing_account(
        db,
        scope=scope,
        external_account_ref=f"customer:{customer_id}",
        currency=code,
        minor_units=currency(code).minor_units,
        customer_id=customer_id,
    )
    # terms never start before they are recorded, by the database's clock
    starts = db.scalar(select(func.clock_timestamp())) + timedelta(seconds=1)
    # where billing's default terms say a type, the account follows them
    if contract_type_at(db, scope=scope, account_id=account.id, at=starts) is None:
        record_account_terms(
            db,
            command=RecordAccountTermsV1(
                scope=scope,
                billing_account_id=account.id,
                effective_from=starts,
                actor_ref=str(ctx.actor_id),
                reason="account opened by a sale",
                contract_type=_SALE_WRITES,
            ),
        )
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="system" if running_job() else "user",
        actor_id=str(ctx.actor_id),
        action="billing.account.create",
        entity_type="billing_account",
        entity_id=str(account.id),
        details={"customer_id": str(customer_id), "currency": code},
    )
    return ""


def _customer_of(db: Any, tenant_id: UUID, quote: Quote) -> tuple[Any, Any]:
    """The quote's customer (or the one staff said on its order), and the order."""
    order = db.scalar(
        select(SalesOrder).where(
            SalesOrder.tenant_id == tenant_id, SalesOrder.quote_id == quote.id
        )
    )
    customer = quote.customer_id or (None if order is None else order.customer_ref)
    return customer, order


def _quotes_closed(db: Any, tenant_id: UUID, ids: Sequence[Any]) -> dict[Any, str]:
    out = {}
    for quote in db.scalars(
        select(Quote).where(
            Quote.tenant_id == tenant_id,
            Quote.id.in_(ids),
            Quote.status == "accepted",
        )
    ):
        customer, _ = _customer_of(db, tenant_id, quote)
        if customer is not None and _closed(db, tenant_id, customer, quote.currency):
            out[quote.id] = "Closed"
    return out


def _reopen_quote_account(ctx: ListContext, quote_id: UUID) -> None:
    """The button on an accepted quote: billing's own command and right, then
    what a closed account had held back. The minute jobs do the rest."""
    quote = ctx.db.get(Quote, quote_id)
    customer, order = _customer_of(ctx.db, ctx.tenant_id, quote)
    closed = (
        _closed(ctx.db, ctx.tenant_id, customer, quote.currency)
        if quote.status == "accepted" and customer is not None
        else []
    )
    if not closed:
        raise SaidRefusal("No closed billing account holds this quote back.")
    if why := _come_back(ctx, closed):
        raise SaidRefusal(f"The account stays closed: {why}")
    if order is not None:
        for tell in definitions.CUSTOMER_NAMED:
            tell(ctx.db, ctx.tenant_id, order)


def _account_on_accept(
    ctx: ListContext, model: type, code: str, record_id: UUID, key: Any
) -> None:
    accepting = ("accept", "agree", "accept_by_link", "accept_choice")
    if model is Quote and code in accepting:
        _after_accept(ctx, record_id)


def _after_accept(ctx: ListContext, quote_id: UUID) -> None:
    quote = ctx.db.get(Quote, quote_id)
    if quote is not None and quote.customer_id is not None:
        if why := _open_account(ctx, quote.customer_id, quote.currency):
            for tell in definitions.ACCOUNT_CLOSED:
                tell(ctx.db, ctx.tenant_id, quote.id, why)
        # only now can a new customer's order be paid: send its link
        order = ctx.db.scalar(
            select(SalesOrder).where(
                SalesOrder.tenant_id == ctx.tenant_id,
                SalesOrder.quote_id == quote.id,
            )
        )
        if order is not None:
            _keep_account(ctx.db, ctx.tenant_id, order)
            for tell in definitions.CUSTOMER_NAMED:
                tell(ctx.db, ctx.tenant_id, order)


service.SOLD_ACCOUNT[:] = [lambda db, order: order_account(db, order.tenant_id, order)]
definitions.OPEN_ACCOUNT[:] = [_open_account]
definitions.ACCOUNT_SAYS[:] = [_account_says]
definitions.QUOTES_CLOSED[:] = [_quotes_closed]
definitions.REOPEN_ACCOUNT[:] = [_reopen_quote_account]


def _cannot_be_paid(db: Any, tenant_id: UUID, order: SalesOrder) -> bool:
    return order_account(db, tenant_id, order) is None


paid.CANNOT_BE_PAID[:] = [_cannot_be_paid]
paid.MONEY_COMING[:] = [_account_money]


def _bank_options(ctx: ListContext) -> Sequence[tuple[str, str]]:
    banks = [(code, label) for code, label, _ in banks_offered(ctx.db, ctx.tenant_id)]
    return [*banks, ("not known", "Not known yet")]


PAYMENT: Final = resource(
    OrderPayment,
    create=_make,
    changes=False,
    refusals=_REFUSALS,
    # read only when the same money may already be in
    ask=(
        ActionField(
            "paid_into",
            T("sales.pay.paid_into", "Paid into"),
            "select",
            options=_bank_options,
        ),
        ActionField(
            "why_another",
            T("sales.pay.another", "It's another payment, because …"),
            "textarea",
        ),
        ActionField(
            "other_money",
            T("sales.pay.other_money", "It's not the booked bank line, because …"),
            "textarea",
        ),
        ActionField(
            "why_after_bounce",
            T("sales.pay.after_bounce", "Why, without a bank line (after a bounce)"),
            "textarea",
        ),
    ),
    filter_words=(
        FilterSpec(
            "order_id",
            T("sales.filter.order", "Sales order"),
            common=False,
            record="order",
        ),
    ),
    computed=(computed("standing", "The order's money now", _standing),),
)

#: What this composition stands on beyond plain sales.
_MONEY = ("billing", "money_flows")
DECLARED_WITH_MONEY = dict(DECLARED)
DECLARED_WITH_MONEY["followers"] = (
    *DECLARED.get("followers", ()),
    Follower("action", _account_on_accept),
)
DECLARED_WITH_MONEY["jobs"] = (
    *DECLARED.get("jobs", ()),
    JobSpec(
        code="check_order_tax",
        handler="dotmac_sales.billed:check_order_tax",
        plane=ModulePlane.TENANT,
        interval_seconds=3600,
        mode="own_session",
    ),
)
DECLARED_WITH_MONEY["event_handlers"] = (
    *DECLARED.get("event_handlers", ()),
    *(
        EventHandlerSpec(
            event_type=event,
            name=name,
            handler="dotmac_sales.billed:release_order_money",
            after_absence="nothing: the money stays set aside for a person",
        )
        for event, name in (
            (ORDER_CANCELLED_EVENT, "sales.order_money.cancelled"),
            (LINE_CANCELLED_EVENT, "sales.order_money.line_cancelled"),
        )
    ),
)
DECLARED_WITH_MONEY["audit_actions"] = (
    *DECLARED.get("audit_actions", ()),
    "sales.order.tax_lowered",
)
DECLARED_WITH_MONEY["dependencies"] = (*DECLARED["dependencies"], *_MONEY)
#: The pay link exists only where everything it stands on runs.
# registered with the composition that has a page for it
register_specs([ORDER_PAY_LINK])
DECLARED_WITH_MONEY["links"] = (
    *DECLARED.get("links", ()),
    LinkRef(
        "dotmac_sales.pay_link:module",
        ("sales", "billing", "money_flows", "payments", "integration"),
    ),
)
DECLARED_WITH_MONEY["settings_pages"] = tuple(
    replace(
        page,
        fields=(
            *page.fields,
            SettingsField(
                "sales",
                "order_pay_link",
                "switch",
                section="leads",
                checks=(),
            ),
            *(
                SettingsField(
                    spec.domain.value,
                    spec.key,
                    "number",
                    section="leads",
                    checks=(),
                )
                for spec in ORDER_PAY.settings()
            ),
        ),
    )
    if page.code == "sales.general"
    else page
    for page in DECLARED["settings_pages"]
)
DECLARED_WITH_MONEY["extension_points"] = (
    *DECLARED.get("extension_points", ()),
    ExtensionPoint(
        PAID_TWICE_POINT,
        Partner,
        absent=Absence.STILL_ASKED,
        asks=(Ask("ask", when="save"),),
    ),
)
DECLARED_WITH_MONEY["asks"] = (
    "billing.payment.receive",
    "billing.pay_back.ask",
    "billing.invoice.credit",
    "billing.earmark.hold",
    "billing.invoice.issue",
    "billing.account.reopen",
)
DECLARED_WITH_MONEY["contributions"] = (
    *DECLARED.get("contributions", ()),
    Contribution(CHARGE_SOURCES_POINT, CHARGE_SOURCE),
)
DECLARED_WITH_MONEY["permissions"] = (
    *DECLARED["permissions"],
    PermissionSpec(
        _CHANGE,
        "Take a deposit for an order, use it or give it back.",
        default_roles=(_CHANGE,),
        sensitive=True,
    ),
)
DECLARED_WITH_MONEY["relations"] = (
    *DECLARED["relations"],
    RelationSpec(
        key="payments",
        label=T("sales.relation.payments", "Deposits and refunds"),
        of="order",
        list_code=PAYMENT.kind.declared.spec.code,
        filter="order_id",
        create="create",
    ),
)

module: ModuleManifest = module_manifest(
    *ALL_RESOURCES,
    PAYMENT,
    dependencies=(*DECLARED["dependencies"], "billing", "money_flows"),
    **{k: v for k, v in DECLARED_WITH_MONEY.items() if k != "dependencies"},
)
