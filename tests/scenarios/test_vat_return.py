"""A VAT return with a real sale and a real purchase in it: company and customer
details, a 7.5% rule for each side, a prepaid plan bought and invoiced, a
supplier's bill with tax booked, then the month's return made, approved and
filed. The return is laid out as sales less purchases: a box of tax on sales, one
of tax on purchases, and one worked out from the two, which is the amount paid.
By hand: 7.50 less 3.00 is 4.50. A draft is worked out
again before it is prepared. The amount is recorded as paid from the bank, the
authority's acceptance is noted, its receipt is kept on the return (a wrong one
replaced, both staying), and the registers are read, with an earlier period that
was never filed shown late. One person; a second only where switched on.

An invoice is dated by the database's clock, and no setting or typed day moves
it. So the sale is made today, and only the day the return is made is moved on:
`returns` is told it is the first day of next month (a stand-in). Written new,
not run.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_accounting.contracts import SavePostingRules
from dotmac_accounting.posting_catalogue import RoleCatalogue, RoleCatalogueRegistry
from dotmac_accounting.posting_config import save_posting_rules
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import DatasetQuery, Viewer
from dotmac_kernel.doctype_resource import (
    add_staff_file,
    replace_staff_file,
    resource_of,
)
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Currency
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_tax import report_pages, returns, service
from dotmac_tax.books import RETURN_KEY, TAX_OWED, catalogue_data
from dotmac_tax.contracts import StatutoryReportBoxInput
from dotmac_tax.forms import publish_rule
from dotmac_tax.models import (
    TaxDeterminationSet,
    TaxFilingObligation,
    TaxPayment,
    TaxReturn,
)
from dotmac_tax.settings import RETURN_NEEDS_APPROVAL, RETURN_SECOND_PERSON
from sqlalchemy import select

from tests.scenarios.books import _NoTaxKeys, open_account
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import (
    BOOK_BILL,
    LAYOUT,
    SETUP,
    TAX_OFFICER,
    TAX_PAYER,
    TREASURY,
    TYPE_BILL,
    of,
)
from tests.scenarios.supplying import new_supplier
from tests.scenarios.test_supplier_is_paid import _supplier

#: Makes a return's layout and gives its id.
Layout = Callable[[Cast, Held, str], UUID]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _by_side(cast: Cast, held: Held, key: str) -> UUID:
    with cast.staff("setup", LAYOUT) as ctx:
        _lay_out(ctx, held, key)
    return UUID(held.ids["layout"])


def _lay_out(ctx: ListContext, held: Held, key: str) -> None:
    make(
        ctx,
        held,
        f"{key}:layout",
        "layout",
        "return_layout",
        given={
            "jurisdiction_id": held.ids["jurisdiction"],
            "code": f"vat-{held.run[:8]}",
            "name": "VAT",
            "payable_box_code": "net",
        },
    )
    tax = held.ids["tax_code"]
    for code, code_id, side, adds, takes_off in (
        ("sales", tax, "output", "", ""),
        ("purchases", tax, "input", "", ""),
        ("net", "", "", "sales", "purchases"),
    ):
        make(
            ctx,
            held,
            f"{key}:box:{code}",
            f"box {code}",
            "return_box",
            given={
                "definition_id": held.ids["layout"],
                "box_code": code,
                "label": code,
                "tax_code_id": code_id,
                "side": side,
                "adds": adds,
                "takes_off": takes_off,
                "value_source": "tax_amount",
                "multiplier": "1",
            },
        )


def _definition(ctx: ListContext, held: Held) -> UUID:
    """A return with the tax in one box, both sides added: for a walk that has
    one side only."""
    return service.create_statutory_report_definition(
        ctx.db,
        tenant_id=ctx.tenant_id,
        jurisdiction_id=UUID(held.ids["jurisdiction"]),
        code=f"vat-{held.run[:8]}",
        name="VAT",
        currency=Currency("NGN", 2),
        payable_box_code="1",
        boxes=(
            StatutoryReportBoxInput(
                box_code="1",
                label="Tax on sales",
                sequence=1,
                tax_code_id=UUID(held.ids["tax_code"]),
                value_source="tax_amount",
                multiplier=Decimal(1),
            ),
        ),
    ).id


def _sale(cast: Cast, held: Held, key: str, layout_of: Layout) -> UUID:
    """One invoiced sale of this month, a purchase, and a return layout.
    Returns the layout."""
    invoiced(cast, held, key)
    with cast.staff("setup", SETUP) as ctx:
        publish_rule(
            ctx,
            uuid4(),
            {
                "tax_code_id": UUID(held.ids["tax_code"]),
                "version": 2,
                "effective_from": ctx.now.date(),
                "priority": 1,
                "fact_kind": "purchase",
                "recognition_basis_code": "invoice",
                "transaction_side": "input",
                "calculation_method": "percentage",
                "rate": Decimal("0.075"),
                "recoverable_rate": Decimal(1),
            },
        )
    layout = layout_of(cast, held, key)
    _purchase(cast, held, f"{key}:purchase")
    return layout


def _purchase(cast: Cast, held: Held, key: str) -> None:
    """A supplier's bill of 40.00 with 3.00 tax, typed and booked."""
    # who types a bill makes no accounts: they are there first
    with cast.staff("setup", SETUP) as ctx:
        for name, group in (("owed", "owed"), ("vat_in", "asset"), ("bought", "cost")):
            open_account(ctx, held, name, group)
    held.ids["supplier"] = new_supplier(cast, held, f"{key}:supplier")
    with cast.staff("accounts", of(TYPE_BILL)) as ctx:
        today = ctx.now.date().isoformat()
        given = {
            "supplier": _supplier(ctx, held),
            "liability_account": open_account(ctx, held, "owed", "owed"),
            "billed_on": today,
            "received_on": today,
        }
        line = {
            "billed": "1",
            "unit_price": "40.00",
            "tax": "3.00",
            "tax_account": open_account(ctx, held, "vat_in", "asset"),
            "tax_code": held.ids["tax_code"],
            "expense_account": open_account(ctx, held, "bought", "cost"),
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
    with cast.staff("accounts", of(BOOK_BILL)) as ctx:
        act(ctx, held, f"{key}:book", "bill", "supplier_bill", "book")


def _pay(cast: Cast, held: Held, key: str, period: UUID) -> None:
    """The filed return's amount, recorded as paid from the bank."""
    with cast.staff("setup", SETUP) as ctx:
        owed = open_account(ctx, held, "tax_owed", "owed")
        cash = open_account(ctx, held, "bank", "asset")
        catalogues = RoleCatalogueRegistry()
        catalogues.register(RoleCatalogue.from_data(catalogue_data()))
        save_posting_rules(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=SavePostingRules(
                "tax",
                {TAX_OWED: {RETURN_KEY: {"*": owed}}},
                "scenario",
                ctx.actor_id,
            ),
            catalogues=catalogues,
            tax_keys=_NoTaxKeys(),
            idempotency_key=f"{key}:tax-rules",
            idempotency_expires_at=None,
        )
    with cast.staff("treasury", TREASURY) as ctx:
        make(
            ctx,
            held,
            f"{key}:bank",
            "bank",
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": cash},
        )
    with cast.staff("tax payer", TAX_PAYER) as ctx:
        made = ctx.db.scalars(
            select(TaxReturn).where(TaxReturn.obligation_id == period)
        ).one()
        carry_out(
            ctx,
            TaxReturn,
            "record_payment",
            made.id,
            key=f"{key}:paid",
            values={
                "bank_account": held.ids["bank"],
                "amount": "4.50",
                "reference": f"R-{held.run[:8]}",
                "how": "paid",
            },
        )
    with cast.staff("tax payer", TAX_PAYER) as ctx:
        paid = ctx.db.scalars(
            select(TaxPayment).where(TaxPayment.obligation_id == period)
        ).one()
        assert (str(paid.status), paid.tax_amount) == ("recorded", Decimal("4.50"))
        assert balance(ctx, cash) == Decimal("-4.50"), "the bank's account"


def _keep_receipt(cast: Cast, key: str, period: UUID) -> None:
    """The authority's answer, then its receipt on the filed return."""
    item = resource_of("tax.tax_return")
    road = record_files_road()
    assert item is not None and road is not None and road.staff_named is not None
    with cast.staff("tax officer", TAX_OFFICER) as ctx:
        made = ctx.db.scalars(
            select(TaxReturn).where(TaxReturn.obligation_id == period)
        ).one()
        carry_out(
            ctx,
            TaxReturn,
            "accept",
            made.id,
            key=f"{key}:accept",
            values={"authority_reference": "made-up-answer"},
        )
    with cast.staff("tax officer", TAX_OFFICER) as ctx:
        for words in ("wrong receipt", "receipt"):
            # the files check asks for a PDF's start and its end
            content = f"%PDF-1.4\n% {words}\nstartxref\n0\n%%EOF\n".encode()
            add_staff_file(ctx, item, made.id, [content])
    with cast.staff("tax officer", TAX_OFFICER) as ctx:
        first, second = (one for one, _, _ in road.staff_named(ctx, item.code, made.id))
        replace_staff_file(ctx, item, made.id, first, second, "The wrong one")
        assert len(road.staff_named(ctx, item.code, made.id)) == 2, "one was lost"
        assert item.kept_files is not None
        assert first in item.kept_files.notes(ctx, made.id)


def _registers(cast: Cast, period: UUID, earlier: date) -> None:
    """What was filed, and what is owed by period with the late one."""
    with cast.acting("report reader", "head_of_finance") as ctx:
        viewer = Viewer(ctx.actor.id, ctx.can, "staff")

        def rows(code: str) -> list:
            data = next(d for d in report_pages.DATASETS if d.code == code)
            query = DatasetQuery(
                viewer=viewer,
                columns=tuple(column.name for column in data.columns),
                filters={},
                after=None,
                limit=50,
            )
            return list(
                data.reader.page(ctx.db, TenantScope(ctx.tenant_id), query).rows
            )

        assert rows("tax.filed"), "nothing in the register of filed tax"
        owed = {row["from"]: row for row in rows("tax.liability")}
        late = owed[earlier]
        assert late["state"] == "No return" and late["late_days"] > 0, late
        assert any(
            row["payment"] == "Paid" and row["late_days"] == 0 for row in owed.values()
        ), owed
        assert rows("tax.withheld_from_us") == [], "nothing was withheld here"


class _NextMonth(date):
    @classmethod
    def today(cls) -> date:
        return (date.today().replace(day=28) + timedelta(days=4)).replace(day=1)


@pytest.mark.journey("J44")
@pytest.mark.journey("E32")
def test_a_months_return_is_filed(cast: Cast) -> None:
    _walk(cast, second=False)


def _walk(cast: Cast, second: bool, layout_of: Layout = _by_side) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    end = _NextMonth.today() - timedelta(days=1)
    definition = _sale(cast, held, key, layout_of)
    with cast.staff("setup", SETUP) as ctx:
        for spec in (RETURN_SECOND_PERSON, RETURN_NEEDS_APPROVAL):
            upsert_by_key(
                ctx.db,
                spec.domain,
                spec.key,
                "true" if second else "false",
                tenant_id=ctx.tenant_id,
            )
        period = service.create_filing_obligation(
            ctx.db,
            tenant_id=ctx.tenant_id,
            definition_id=definition,
            obligation_ref=f"P-{held.run[:8]}",
            period_start=today.replace(day=1),
            period_end=end,
            due_on=end + timedelta(days=21),
            taxpayer_ref="made-up",
        ).id
        # a month before it that nobody files: it is what shows as late
        before = today.replace(day=1) - timedelta(days=1)
        service.create_filing_obligation(
            ctx.db,
            tenant_id=ctx.tenant_id,
            definition_id=definition,
            obligation_ref=f"L-{held.run[:8]}",
            period_start=before.replace(day=1),
            period_end=before,
            due_on=today - timedelta(days=1),
            taxpayer_ref="made-up",
        )

    # made, then worked out again while still a draft: one return
    # by the button on the month's row
    for round_ in range(2):
        with cast.staff("tax officer", TAX_OFFICER) as ctx:
            with planted(returns, "date", _NextMonth):
                carry_out(
                    ctx,
                    TaxFilingObligation,
                    "make_return",
                    period,
                    key=f"{key}:make:{round_}",
                )

    def press(who: str, action: str, suffix: str = "", **values: str) -> None:
        with cast.staff(who, TAX_OFFICER) as ctx:
            made = ctx.db.scalars(
                select(TaxReturn).where(TaxReturn.obligation_id == period)
            ).one()
            carry_out(
                ctx,
                TaxReturn,
                action,
                made.id,
                key=f"{key}:{action}{suffix}",
                values=values,
            )

    press("tax officer", "prepare")
    if second:
        # the module's refusal
        with pytest.raises(ConflictError, match="return preparer cannot approve"):
            press("tax officer", "approve", ":own")
        press("second officer", "approve")
    press("tax officer", "file", filing_reference=f"F-{held.run[:8]}")

    with cast.staff("tax officer", TAX_OFFICER) as ctx:
        made = ctx.db.scalars(
            select(TaxReturn).where(TaxReturn.obligation_id == period)
        ).one()
        assert str(made.status) == "filed"
        sides = set(
            ctx.db.scalars(
                select(TaxDeterminationSet.transaction_side).where(
                    TaxDeterminationSet.tenant_id == ctx.tenant_id
                )
            )
        )
        assert "output" in sides, "[money-flows] the sale's tax is not in the register"
        assert "input" in sides, "[payables] the bill's tax is not in the register"
        assert made.payable_amount == Decimal("4.50"), "not sales tax less purchase"
    _pay(cast, held, key, period)
    _keep_receipt(cast, key, period)
    _registers(cast, period, before.replace(day=1))
