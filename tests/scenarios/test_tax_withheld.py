"""A customer keeps tax back from what they pay. Finance keeps an account
customers may transfer to, publishes the rate and says which customer keeps it;
the typed invoice then expects it. The accountant records it on the invoice and
reads it in the report of tax kept from us and in the ageing; the head of
finance takes it back again. Written new, not run.

By hand: 200.00 and VAT 15.00 is 215.00; 5% of 200.00 is 10.00. With the plan's
107.50 the customer owes 322.50, and 312.50 once the tax is recorded.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_banking.customer_accounts import accounts_for_customers
from dotmac_billing.models import BillingDocument
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import installed_datasets
from dotmac_kernel.datasets import DatasetQuery, Use, Viewer
from dotmac_kernel.testing.kind_conformance import World
from dotmac_reporting.figures import reports_for, run_report

from tests.scenarios.books import book_withholding, open_account
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, balance

#: Who does what, hired with the pack's roles.
HEAD = ("head of finance", "head_of_finance")
ACCOUNTANT = ("accountant", "accountant")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J44")
def test_tax_a_customer_keeps_back(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    today = datetime.now(UTC).date().isoformat()

    # the account customers are told to pay into
    with cast.acting(*HEAD) as ctx:
        make(
            ctx,
            held,
            f"{key}:bank",
            "bank",
            "bank_account",
            given={
                "currency_code": "NGN",
                "cash_account_ref": held.ids["account:cash"],
                "holds": "our_money",
            },
        )
    bank = UUID(held.ids["bank"])
    for step, values in (
        ("change_number", {"new_number": "0000000001", "reason": "Made up"}),
        (
            "offer_to_customers",
            {
                "name_read": "Made-up Company",
                "bank_read": "Made-up Bank",
                "code_read": "000",
                "why": "Made up",
            },
        ),
    ):
        with cast.acting(*HEAD) as ctx:
            model = kind("bank_account").model
            carry_out(ctx, model, step, bank, key=f"{key}:{step}", values=values)
    with cast.acting(*HEAD) as ctx:
        told = accounts_for_customers(ctx.db, ctx.tenant_id, "NGN")
        assert [one.number for one in told] == ["0000000001"], told

    # the tax, its rate and who keeps it
    with cast.acting(*ACCOUNTANT) as ctx:
        open_account(ctx, held, "withholding", "asset")
    with cast.acting(*HEAD) as ctx:
        make(
            ctx,
            held,
            f"{key}:kept",
            "kept",
            "tax_code",
            given={
                "jurisdiction_id": held.ids["jurisdiction"],
                "code": "wht",
                "name": "Kept back",
                "tax_kind_code": "withholding",
                "description": "",
                "ends_on": "",
            },
        )
    with cast.acting(*HEAD) as ctx:
        book_withholding(ctx, held, "wht", key)
    with cast.acting(*HEAD) as ctx:
        make(
            ctx,
            held,
            f"{key}:rate",
            "rate",
            "tax_rule",
            given={
                "tax_code_id": held.ids["kept"],
                "version": "1",
                "effective_from": today,
                "effective_to": "",
                "priority": "1",
                "fact_kind": "sale",
                "recognition_basis_code": "invoice",
                "transaction_side": "withheld_from_us",
                "calculation_method": "percentage",
                "rate": "0.05",
                "fixed_amount": "",
                "inclusive": "",
                "recoverable_rate": "0",
                "party_category": "",
                "supply_category": "",
                "place_code": "",
                "treatment_code": "standard_rated",
                "calculation_sequence": "100",
                "calculation_base_code": "source_amount",
            },
        )
    with cast.acting(*HEAD) as ctx:
        act(
            ctx,
            held,
            f"{key}:classify",
            "kept",
            "tax_code",
            "classify",
            values={
                "subject_kind": "party",
                "subject": held.ids["customer"],
                "category": "withholder",
                "from": today,
                "basis": "letter",
            },
        )

    # the invoice that expects it
    with cast.acting(*ACCOUNTANT) as ctx:
        make(
            ctx,
            held,
            f"{key}:draft",
            "draft",
            "invoice_draft",
            given={
                "billing_account_id": held.ids["account_of_customer"],
                "note": "Typed by hand",
                "invoice_date": "",
                "due_date": "",
                "series_code": "",
            },
            lines={
                "invoice_draft_line": [
                    {
                        "tax_category": "std",
                        "price_includes_tax": "false",
                        "what_for": "installation",
                        "description": "Installation",
                        "quantity": "1",
                        "price": "200.00",
                        "discount": "",
                        "period_from": "",
                        "period_to": "",
                    }
                ]
            },
        )
    with cast.acting(*ACCOUNTANT) as ctx:
        act(ctx, held, f"{key}:issue", "draft", "invoice_draft", "issue")
    with cast.acting(*ACCOUNTANT) as ctx:
        row = ctx.db.get(kind("invoice_draft").model, UUID(held.ids["draft"]))
        invoice = row.invoice_id
        assert balance(ctx, held.ids["account:receivable"]) == Decimal("322.50")

    # recorded on the invoice, and in the report of tax kept from us
    with cast.acting(*ACCOUNTANT) as ctx:
        carry_out(ctx, BillingDocument, "tax_withheld", invoice, key=f"{key}:kept")
    with cast.acting(*ACCOUNTANT) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == Decimal("312.50")
        assert balance(ctx, held.ids["own:withholding"]) == Decimal("10.00")
        data = next(d for d in installed_datasets() if d.code == "tax.withheld_from_us")
        query = DatasetQuery(
            Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db),
            ("id", "expected", "withheld"),
            {},
            None,
            50,
            road=Use.LIST,
        )
        rows = data.reader.page(ctx.db, TenantScope(ctx.tenant_id), query).rows
        assert [(row["expected"], row["withheld"]) for row in rows] == [
            (Decimal("10.00"), Decimal("10.00"))
        ], rows

    # taken back: owed again, and shown by its age
    with cast.acting(*HEAD) as ctx:
        carry_out(ctx, BillingDocument, "reverse_withheld", invoice, key=f"{key}:back")
    with cast.acting(*ACCOUNTANT) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == Decimal("322.50")
        viewer = Viewer(ctx.actor.id, ctx.can, "staff")
        offered = {item.code: item for item in reports_for(viewer)}
        figures = run_report(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            viewer=viewer,
            shape=offered["billing.customer_ageing"].shape,
            now=datetime.now(UTC),
        )
        assert "322.5" in str(figures), "the debt is not in the ageing"
