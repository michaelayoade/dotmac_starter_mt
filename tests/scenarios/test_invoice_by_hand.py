"""An invoice somebody types for a postpaid customer: drafted, then issued.
Needs build/invoice-by-hand joined.
The people are hired from the standard pack; who approves is the process's own
default (an accountant), never an answer of the walk.

By hand, beside the plan's 100.00 and 7.50 already owed: installation 1 x
200.00 (VAT 15.00); equipment 2 x 50.00 less 10.00 is 90.00 (VAT 6.75); the
typed invoice is 290.00 and 21.75, so 311.75, and 419.25 is owed in all.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from itertools import count
from uuid import UUID

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, Missing, act, gap, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import BY_HAND, FINANCE


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _draft(cast: Cast, held: Held, key: str) -> None:
    common = {"tax_category": "std", "price_includes_tax": "false"}
    with cast.acting("desk", "receivables_clerk") as ctx:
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
                        **common,
                        "what_for": "installation",
                        "description": "Installation",
                        "quantity": "1",
                        "price": "200.00",
                        "discount": "",
                        "period_from": "",
                        "period_to": "",
                    },
                    {
                        **common,
                        "what_for": "equipment",
                        "description": "Two access points",
                        "quantity": "2",
                        "price": "50.00",
                        "discount": "10.00",
                        "period_from": "",
                        "period_to": "",
                    },
                ]
            },
        )


def test_a_typed_invoice_is_issued(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    _draft(cast, held, key)
    with cast.staff("finance", FINANCE) as ctx:
        owed = balance(ctx, held.ids["account:receivable"])
        assert owed == Decimal(TOTAL), "a draft books something"
    with cast.acting("desk", "receivables_clerk") as ctx:
        act(ctx, held, f"{key}:issue", "draft", "invoice_draft", "issue")
    with cast.staff("desk", BY_HAND) as ctx:
        row = ctx.db.get(kind("invoice_draft").model, UUID(held.ids["draft"]))
        assert row.status == "issued" and row.invoice_id is not None
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == Decimal("419.25")
        sold = balance(ctx, held.ids["account:revenue"]) + balance(
            ctx, held.ids["account:sales_discount"]
        )
        assert sold == Decimal("-390.00"), "the sale less the discount"
    raise Missing(
        "a typed invoice, not fully played:\n"
        + gap("billing", "its paper as the customer gets it, and sending it")
    )


def test_a_typed_invoice_waits_for_approval(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    with cast.staff("finance", FINANCE) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("billing"),
            "typed_invoice_needs_approval",
            "true",
            tenant_id=ctx.tenant_id,
        )
    _draft(cast, held, key)

    presses = count()

    roles = {"desk": "receivables_clerk", "second approver": "accountant"}

    def press(who: str, action: str) -> None:
        # each press is its own, on the draft as it then stands
        with cast.acting(who, roles[who]) as ctx:
            once = f"{key}:{next(presses)}"
            act(ctx, held, once, "draft", "invoice_draft", action)

    with pytest.raises(ActionRefused):
        press("desk", "issue")
    press("desk", "submit")
    with pytest.raises(ActionRefused):
        press("desk", "approve")
    press("second approver", "approve")
    press("desk", "issue")
    with cast.staff("desk", BY_HAND) as ctx:
        row = ctx.db.get(kind("invoice_draft").model, UUID(held.ids["draft"]))
        assert row.status == "issued", "approved and still not issued"
