"""The company the contractors' visit-bill cases stand on: books, one person who
works for us as a contractor (a supplier), their approved visit, our sheet, its
booking and its payment. By commands and the pages' own actions.

Figures: one visit of 10,000 before tax; tax on bills 7.5%; where switched on,
5% withheld from suppliers when they are paid.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from dotmac_kernel.doctype_resource import resource_of, send
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_payables import visits, withholding
from dotmac_payables.models import PaymentObligation, SupplierInvoice, SupplierPayment
from dotmac_payables.records import (
    SupplierBill,
    SupplierCredit,
    SupplierVisit,
)
from dotmac_tax.forms import (
    create_authority,
    create_code,
    create_jurisdiction,
    publish_rule,
)
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import func, select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import (
    APPROVE_PAYMENT,
    BOOK_BILL,
    DISPATCH,
    DO_VISIT,
    PAY_SUPPLIER,
    PREPARE_PAYMENT,
    SETUP,
    TAX_SETUP,
    of,
)
from tests.scenarios.supplying import approve_payment, by_hand

DISPATCHER = of(DISPATCH, DO_VISIT)
#: Sees visits and may approve what the installer earns.
AMOUNT = frozenset(
    {
        "work_orders.visit.read",
        "work_orders.earning.approve",
        # opened by approve for a person; a walk names it (D-1665)
        "work_orders.earning.read",
    }
)
#: "Not good, send back" of a visit whose amount is approved.
SENDER = DISPATCHER | AMOUNT | {"work_orders.material.book"}
BILLER = frozenset(
    {
        "accounting.account.read",
        "payables.supplier.read",
        "payables.supplier_visit.read",
        "payables.supplier_visit.change",
        "payables.supplier_visit.bill",
        "payables.supplier_bill.read",
        "payables.supplier_bill.change",
        "payables.supplier_bill_line.change",
        "payables.supplier_credit.read",
        "payables.supplier_credit.change",
    }
)
BOOKER = of(BOOK_BILL) | {
    "payables.supplier_credit.read",
    "payables.supplier_credit.book",
    "payables.supplier_credit_use.apply",
}
_VISIT = "work_orders.visit"
EARNS = Decimal("10000.00")


@dataclass
class Contractor:
    cast: Cast
    held: Held
    key: str
    person: UUID

    def account(self, name: str) -> str:
        return self.held.ids[f"own:{name}"]

    def stands(self, name: str) -> Decimal:
        with self.cast.staff("accounts", frozenset({"accounting.account.read"})) as ctx:
            return balance(ctx, self.account(name))


def _setting(cast: Cast, spec: object, value: str) -> None:
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            spec.domain,  # type: ignore[attr-defined]
            spec.key,  # type: ignore[attr-defined]
            value,
            tenant_id=ctx.tenant_id,
        )


def _rule(ctx: ListContext, code: UUID, **said: object) -> None:
    publish_rule(
        ctx,
        uuid4(),
        {
            "tax_code_id": code,
            "version": 1,
            "effective_from": ctx.now.date(),
            "priority": 1,
            "calculation_method": "percentage",
            **said,
        },
    )


def contractor(
    cast: Cast, *, deferred: bool = False, withheld: bool = False
) -> Contractor:
    """A contractor with their terms, billing of visits switched on and our own
    sheet bookable. ``deferred``: the tax of their invoice is claimed only when
    it is paid. ``withheld``: 5% is kept back from what suppliers are paid."""
    held = Held()
    key = f"case:{held.run}"
    person = cast.person("technician")
    cast.person("customer")
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        for name, group in (
            ("owed", "owed"),
            ("cost", "cost"),
            ("bank", "asset"),
            ("vat_in", "asset"),
            ("vat_waits", "asset"),
            ("wht", "owed"),
        ):
            open_account(ctx, held, name, group)
    made = Contractor(cast, held, key, person)
    with cast.staff("tax", of(TAX_SETUP)) as ctx:
        authority = create_authority(ctx, uuid4(), {"code": "made", "name": "Made"})
        place = create_jurisdiction(
            ctx,
            uuid4(),
            {
                "authority_id": authority,
                "code": "made",
                "name": "Made up",
                "country_code": "ZZ",
                "currency_code": "NGN",
            },
        )
        codes = {
            kind_code: create_code(
                ctx,
                uuid4(),
                {
                    "jurisdiction_id": place,
                    "code": kind_code,
                    "name": kind_code,
                    "tax_kind_code": kind_code,
                },
            )
            for kind_code in ("vat", "wht")
        }
        _rule(
            ctx,
            codes["vat"],
            fact_kind="purchase",
            recognition_basis_code="invoice",
            transaction_side="input",
            rate=Decimal("0.075"),
            recoverable_rate=Decimal(1),
        )
        _rule(
            ctx,
            codes["wht"],
            fact_kind=str(withholding.FACT_KIND.default),
            recognition_basis_code=str(withholding.BASIS.default),
            transaction_side="withholding",
            rate=Decimal("0.05"),
            recoverable_rate=Decimal(0),
        )
    if deferred:
        _defer(made)
    _setting(cast, withholding.ANSWER, "yes" if withheld else "no")
    if withheld:
        _setting(cast, withholding.JURISDICTION, str(place))
        _setting(cast, withholding.ACCOUNT, made.account("wht"))
    tax_account = made.account("vat_waits" if deferred else "vat_in")
    with cast.staff("setup", SETUP | {"payables.supplier.change"}) as ctx:
        make(
            ctx,
            held,
            f"{key}:terms",
            "terms",
            "supplier",
            given={
                "existing_supplier": str(person),
                "liability_account": made.account("owed"),
                "expense_account": made.account("cost"),
                "tax_account": tax_account,
                "tax_code": str(codes["vat"]),
            },
        )
    cast.switch_on(visits.VISIT_BILLING)
    cast.switch_on(visits.SHEET_BOOKABLE)
    return made


def _defer(made: Contractor) -> None:
    """Tax booked to ``vat_waits`` is claimed, into ``vat_in``, when it is paid.
    No page declares it: the module's command."""
    from dotmac_kernel.cache import TenantScope
    from dotmac_payables import DeclareTaxDeferral, declare_tax_deferral

    with made.cast.staff("setup", SETUP) as ctx:
        declare_tax_deferral(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=DeclareTaxDeferral(
                made.account("vat_waits"),
                made.account("vat_in"),
                2,
                ctx.actor_id,
                "made-up decision",
            ),
            idempotency_key=f"{made.key}:defer",
            idempotency_expires_at=None,
            declared_at=datetime.now(UTC),
        )


def approved_visit(made: Contractor, name: str = "visit", amount: str = "") -> UUID:
    """A visit of the contractor's, done, with its amount approved."""
    cast, held, key = made.cast, made.held, f"{made.key}:{name}"
    with cast.staff("dispatch", DISPATCHER) as ctx:
        make(
            ctx,
            held,
            key,
            name,
            "visit",
            given={
                "customer_id": str(cast.person("customer")),
                "warehouse_id": "",
                "address": "1 Made-up Road",
            },
        )
        act(
            ctx,
            held,
            f"{key}:plan",
            name,
            "visit",
            "plan",
            values={
                "installer": str(made.person),
                "set_scheduled_start": ctx.now.isoformat(),
                "set_scheduled_end": (ctx.now + timedelta(hours=1)).isoformat(),
            },
        )
    visit = UUID(held.ids[name])
    for step in ("start", "complete"):
        with cast.staff("dispatch", DISPATCHER) as ctx:
            carry_out(ctx, WorkOrder, step, visit, key=f"{key}:{step}", values={})
    say_amount(made, visit, amount or str(EARNS), f"{key}:amount")
    approve_amount(made, visit, f"{key}:approve")
    return visit


def say_amount(made: Contractor, visit: UUID, amount: str, key: str) -> None:
    """The visit's "Change": what the installer earns."""
    # typing the amount asks its right (D-1654)
    with made.cast.staff("dispatch", DISPATCHER | AMOUNT) as ctx:
        resource = resource_of(_VISIT)
        assert resource is not None
        version = resource.kind.declared.spec.version
        assert version is not None and version.read is not None
        send(
            ctx,
            resource,
            "change",
            str(visit),
            {"earning_amount": amount, "earning_currency": "NGN"},
            version.read(ctx, str(visit)),
            key=key,
        )


def approve_amount(made: Contractor, visit: UUID, key: str) -> None:
    with made.cast.staff("approver", AMOUNT) as ctx:
        carry_out(ctx, WorkOrder, "approve_earning", visit, key=key)


def approval(made: Contractor, visit: UUID) -> tuple[Decimal, bool]:
    """(the visit's amount, whether it stands approved)."""
    with made.cast.staff("dispatch", DISPATCHER) as ctx:
        row = ctx.db.get(WorkOrder, visit)
        assert row is not None
        return Decimal(row.earning_amount), row.earning_approved_at is not None


def register_row(ctx: ListContext, visit: UUID) -> SupplierVisit:
    return ctx.db.scalars(
        select(SupplierVisit).where(
            SupplierVisit.tenant_id == ctx.tenant_id, SupplierVisit.visit_id == visit
        )
    ).one()


def drafted(made: Contractor, visit: UUID, name: str = "sheet") -> UUID:
    """The visit register is read by its job; "Bill these visits"; our draft."""
    made.cast.run_job("payables", "visit_register")
    with made.cast.staff("biller", BILLER) as ctx:
        row = register_row(ctx, visit).id
        carry_out(
            ctx,
            SupplierVisit,
            "bill_these",
            row,
            key=f"{made.key}:{name}:draft",
        )
    with made.cast.staff("biller", BILLER) as ctx:
        bill = register_row(ctx, visit).bill_id
        assert bill is not None, "no draft was made"
    made.held.ids[name] = str(bill)
    return bill


def book(made: Contractor, ctx: ListContext, bill: UUID) -> None:
    carry_out(ctx, SupplierBill, "book", bill, key=f"{made.key}:book:{bill}")


def booked_sheet(made: Contractor, visit: UUID) -> UUID:
    bill = drafted(made, visit)
    with made.cast.staff("booker", BOOKER) as ctx:
        book(made, ctx, bill)
    return bill


def their_invoice_after(
    made: Contractor,
    sheet: UUID,
    *,
    net: str = "10000.00",
    tax: str = "750.00",
) -> tuple[UUID, UUID]:
    """ "Bill the difference" on our booked sheet: (their bill, the credit that
    takes the sheet back), both drafts."""
    with made.cast.staff("biller", BILLER) as ctx:
        carry_out(
            ctx,
            SupplierBill,
            "bill_difference",
            sheet,
            key=f"{made.key}:difference",
            values={
                "their_number": f"THEIR-{made.held.run[:8]}",
                "their_date": ctx.now.date().isoformat(),
                "their_net": net,
                "their_tax": tax,
            },
        )
    with made.cast.staff("biller", BILLER) as ctx:
        credit = ctx.db.scalars(
            select(SupplierCredit).where(
                SupplierCredit.tenant_id == ctx.tenant_id, SupplierCredit.bill == sheet
            )
        ).one()
        theirs = ctx.db.scalars(
            select(SupplierBill).where(
                SupplierBill.tenant_id == ctx.tenant_id,
                SupplierBill.sheet_number.is_not(None),
                SupplierBill.id != sheet,
            )
        ).one()
        return theirs.id, credit.id


def book_difference(made: Contractor, theirs: UUID, credit: UUID) -> None:
    """The credit first, then their bill: each by its own "Book"."""
    with made.cast.staff("booker", BOOKER) as ctx:
        carry_out(
            ctx, SupplierCredit, "book", credit, key=f"{made.key}:credit:{credit}"
        )
    with made.cast.staff("booker", BOOKER) as ctx:
        book(made, ctx, theirs)


def pay_bill(made: Contractor, bill: UUID, amount: str, name: str) -> Decimal:
    """Prepare, approve and pay ``amount`` of one bill; the tax withheld."""
    cast, held, key = made.cast, made.held, f"{made.key}:{name}"
    with cast.staff("preparer", of(PREPARE_PAYMENT)) as ctx:
        make(
            ctx,
            held,
            key,
            name,
            "supplier_payment",
            given={
                "supplier": str(made.person),
                "currency_code": "NGN",
                "value_date": datetime.now(UTC).date().isoformat(),
                "paid_from_account": made.account("bank"),
            },
            lines={"supplier_payment_line": [{"bill": str(bill), "pay": amount}]},
        )
    with cast.staff("payment approver", of(APPROVE_PAYMENT)) as ctx:
        approve_payment(ctx, held, f"{key}:approve", name)
    with cast.staff("payer", of(PAY_SUPPLIER)) as ctx:
        said = by_hand(ctx, held, name)
        act(ctx, held, f"{key}:pay", name, "supplier_payment", "pay", values=said)
    return withheld_on(made, name)


def withheld_on(made: Contractor, name: str) -> Decimal:
    from dotmac_payables.records import SupplierPaymentSheet

    with made.cast.staff("payer", of(PAY_SUPPLIER)) as ctx:
        sheet = ctx.db.get(SupplierPaymentSheet, UUID(made.held.ids[name]))
        assert sheet is not None
        payment = ctx.db.get(SupplierPayment, UUID(str(sheet.payment)))
        assert payment is not None
        return Decimal(payment.wht_amount)


def owed_on(made: Contractor, bill: UUID) -> Decimal:
    """What the booked bill's invoice still owes."""
    with made.cast.staff("booker", BOOKER) as ctx:
        return Decimal(
            ctx.db.scalar(
                select(func.coalesce(func.sum(PaymentObligation.outstanding_amount), 0))
                .join(
                    SupplierInvoice, SupplierInvoice.id == PaymentObligation.invoice_id
                )
                .where(
                    SupplierInvoice.tenant_id == ctx.tenant_id,
                    SupplierInvoice.procurement_ref == f"supplier_bill:{bill}",
                )
            )
        )


def status_of(made: Contractor, bill: UUID) -> str:
    with made.cast.staff("booker", BOOKER) as ctx:
        row = ctx.db.get(SupplierBill, bill)
        assert row is not None
        return str(row.status)


def billed_on_live(made: Contractor, visit: UUID) -> tuple[UUID | None, str, Decimal]:
    """(the bill the register names, its standing, the amount it was billed at)."""
    with made.cast.staff("biller", BILLER) as ctx:
        row = register_row(ctx, visit)
        return row.bill_id, str(row.standing), Decimal(row.approved)
