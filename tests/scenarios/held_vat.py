"""What the walks of held purchase tax share: a bill of June with 7.50 of VAT on
an account set up to hold it, and what the ledger and the register say of it.

The months are last year's, so that June to October are always past. Made-up
data.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from dotmac_kernel.doctype_resource import save
from dotmac_payables.models import (
    SupplierAdvanceTaxRelease,
    SupplierInvoiceLine,
    SupplierPaymentTaxRelease,
)
from dotmac_tax import charged_standing, service
from dotmac_tax.contracts import TaxRuleInput, TaxRuleSupersessionInput
from dotmac_tax.forms import (
    create_authority,
    create_code,
    create_jurisdiction,
    publish_rule,
)
from sqlalchemy import select

from tests.scenarios import roles
from tests.scenarios.books import open_account, open_books, open_year
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import SETUP, TAX_OFFICER, of
from tests.scenarios.supplying import approve_payment, by_hand, withholds_nothing
from tests.scenarios.test_supplier_is_paid import _supplier

DOOR = ("accounting.account.read", "payables.settings.manage")
UNDOER = ("payables.supplier_payment.read", "payables.supplier_payment.reverse")


def on(month: int, day: int) -> date:
    return date(date.today().year - 1, month, day)


def back(why: str, day: date | None = None) -> dict[str, str]:
    """What the page asks of a step that takes back: why, and the day of its
    entry; today, unless said."""
    return {"why": why, "on_day": (day or datetime.now(UTC).date()).isoformat()}


def _rule() -> dict[str, object]:
    return {
        "version": 1,
        "effective_from": on(1, 1),
        "priority": 1,
        "fact_kind": "purchase",
        "recognition_basis_code": "invoice",
        "transaction_side": "input",
        "calculation_method": "percentage",
        "rate": Decimal("0.075"),
        "recoverable_rate": Decimal(1),
    }


def set_up(cast: Cast, held: Held, key: str) -> None:
    """Books, accounts, a supplier and a purchase tax of 7.5%."""
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        withholds_nothing(ctx)
        # the purchases below are dated last year
        open_year(ctx, held, on(1, 1).year, f"{key}:last-year")
        for name, group in (
            ("owed", "owed"),
            ("bought", "cost"),
            ("vat_held", "asset"),
            ("vat_in", "asset"),
            ("bank", "asset"),
            ("ahead", "asset"),
        ):
            open_account(ctx, held, name, group)
        _supplier(ctx, held)
        authority = create_authority(ctx, uuid4(), {"code": "made", "name": "Made up"})
        place = create_jurisdiction(
            ctx,
            uuid4(),
            {
                "authority_id": authority,
                "code": "made",
                "name": "Made up",
                "country_code": "NG",
                "currency_code": "NGN",
            },
        )
        code = create_code(
            ctx,
            uuid4(),
            {
                "jurisdiction_id": place,
                "code": "std",
                "name": "Standard",
                "tax_kind_code": "vat",
            },
        )
        held.ids["rule"] = str(
            publish_rule(ctx, uuid4(), {"tax_code_id": code, **_rule()})
        )
    held.ids["jurisdiction"], held.ids["tax_code"] = str(place), str(code)


def lower_the_rate(cast: Cast, held: Held, from_day: date) -> None:
    with cast.staff("setup", SETUP) as ctx:
        replacement = TaxRuleInput(
            tax_code_id=UUID(held.ids["tax_code"]),
            **(
                _rule()
                | {"version": 2, "effective_from": from_day, "rate": Decimal("0.05")}
            ),
        )
        service.supersede_tax_rule(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=TaxRuleSupersessionInput(
                predecessor_rule_id=UUID(held.ids["rule"]),
                predecessor_version=1,
                replacement=replacement,
                effective_from=from_day,
                actor_id=UUID(ctx.actor_id),
                published_by_ref="made-up",
                reason="A lower rate",
                evidence_ref="made-up paper",
                source_ref=f"walk:{held.run}",
                source_version="1",
            ),
            published_at=ctx.now,
        )


def press_door(
    cast: Cast, held: Held, key: str, *, held_on: str, goes_to: str, ticked: bool = True
) -> None:
    """New, on "Supplier tax held until paid"."""
    values = {
        "held": held_on,
        "claimed": goes_to,
        "why": "The accountant's memo",
        "accountant": "true" if ticked else "",
    }
    with cast.staff("finance", frozenset(DOOR)) as ctx:
        save(ctx, kind("tax_deferral_policy"), None, values, {}, None, key=key)


def hold_tax(cast: Cast, held: Held, key: str) -> None:
    press_door(
        cast,
        held,
        f"{key}:door",
        held_on=held.ids["own:vat_held"],
        goes_to=held.ids["own:vat_in"],
    )


def typed_bill(
    cast: Cast, held: Held, key: str, *, tax_account: str, tax_code: str | None = None
) -> None:
    """A bill of 10 June: 100.00 and 7.50 of VAT, saved and not yet booked."""
    with cast.staff("accounts", of(roles.TYPE_BILL)) as ctx:
        given = {
            "supplier": held.ids["supplier"],
            "liability_account": held.ids["own:owed"],
            "billed_on": on(6, 10).isoformat(),
            "received_on": on(6, 10).isoformat(),
        }
        line = {
            "billed": "1",
            "unit_price": "100.00",
            "tax": "7.50",
            "tax_account": tax_account,
            "tax_code": held.ids["tax_code"] if tax_code is None else tax_code,
            "tax_not_deductible": "",
            "expense_account": held.ids["own:bought"],
        }
        make(
            ctx,
            held,
            f"{key}:bill",
            "bill",
            "supplier_bill",
            given=given,
            lines={"supplier_bill_line": [line]},
        )


def june_bill(cast: Cast, held: Held, key: str) -> None:
    typed_bill(cast, held, key, tax_account=held.ids["own:vat_held"])
    with cast.staff("booker", of(roles.BOOK_BILL)) as ctx:
        act(ctx, held, f"{key}:book", "bill", "supplier_bill", "book")


def prepare_payment(
    cast: Cast, held: Held, key: str, name: str, amount: str, day: date
) -> None:
    """A payment of the bill, approved and not yet paid."""
    with cast.staff("payer", of(roles.PREPARE_PAYMENT)) as ctx:
        given = {
            "supplier": held.ids["supplier"],
            "currency_code": "NGN",
            "value_date": day.isoformat(),
            "paid_from_account": held.ids["own:bank"],
        }
        make(
            ctx,
            held,
            f"{key}:{name}",
            name,
            "supplier_payment",
            given=given,
            lines={
                "supplier_payment_line": [{"bill": held.ids["bill"], "pay": amount}]
            },
        )
    with cast.staff("approver", of(roles.APPROVE_PAYMENT)) as ctx:
        approve_payment(ctx, held, f"{key}:{name}:approve", name)


def pay(cast: Cast, held: Held, key: str, name: str, amount: str, day: date) -> None:
    prepare_payment(cast, held, key, name, amount, day)
    with cast.staff("payer", of(roles.PAY_SUPPLIER)) as ctx:
        said = by_hand(ctx, held, name)
        act(
            ctx, held, f"{key}:{name}:pay", name, "supplier_payment", "pay", values=said
        )


def vat_period(cast: Cast, held: Held, month: int, last: int) -> UUID:
    """A month's filing period of a return with the tax in one box."""
    from tests.scenarios.test_vat_return import _definition

    with cast.staff("setup", SETUP) as ctx:
        return service.create_filing_obligation(
            ctx.db,
            tenant_id=ctx.tenant_id,
            definition_id=_definition(ctx, held),
            obligation_ref=f"P{month}-{held.run[:8]}",
            period_start=on(month, 1),
            period_end=on(month, last),
            due_on=on(month + 1, 21),
            taxpayer_ref="made-up",
        ).id


def claims(cast: Cast, held: Held) -> list[tuple[date, Decimal]]:
    """What the register holds of each release, oldest release first: the day it
    counts on and what still counts."""
    with cast.staff("officer", TAX_OFFICER) as ctx:
        rows = [
            row
            for model in (SupplierPaymentTaxRelease, SupplierAdvanceTaxRelease)
            for row in ctx.db.scalars(
                select(model).where(model.tenant_id == ctx.tenant_id)
            )
            if not getattr(row, "reverses", False)
        ]
        found = []
        for row in sorted(rows, key=lambda x: x.created_at):
            lines = ctx.db.scalars(
                select(SupplierInvoiceLine.id).where(
                    SupplierInvoiceLine.invoice_id == row.invoice_id
                )
            )
            for line in lines:
                standing = charged_standing(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    source_ref=f"payables.tax_release:{row.id}:{line}",
                )
                if standing is not None:
                    found.append((standing.day, standing.tax.amount))
        return found


def books_say(cast: Cast, held: Held) -> tuple[Decimal, Decimal]:
    """(still held, claimed), as the ledger has them."""
    with cast.staff("accounts", frozenset({"accounting.account.read"})) as ctx:
        return (
            balance(ctx, held.ids["own:vat_held"]),
            balance(ctx, held.ids["own:vat_in"]),
        )


def agrees(cast: Cast, held: Held, waits: str, claimed: str) -> None:
    """The ledger holds these, and the register holds what the ledger claims."""
    assert books_say(cast, held) == (Decimal(waits), Decimal(claimed))
    assert sum((tax for _, tax in claims(cast, held)), Decimal(0)) == Decimal(claimed)
