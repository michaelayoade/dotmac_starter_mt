"""One payment covers two invoices of a customer, and the same money typed
again is questioned.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from dotmac_billing.models import BillingAccount
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import BY_HAND, FINANCE


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E14")
def test_one_payment_two_invoices(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    line = {
        "tax_category": "std",
        "price_includes_tax": "false",
        "what_for": "installation",
        "description": "Installation",
        "quantity": "1",
        "price": "100.00",
        "discount": "",
        "period_from": "",
        "period_to": "",
    }
    with cast.staff("desk", BY_HAND) as ctx:
        given = {
            "billing_account_id": held.ids["account_of_customer"],
            "note": "Typed by hand",
            "invoice_date": "",
            "due_date": "",
            "series_code": "",
        }
        make(
            ctx,
            held,
            f"{key}:draft",
            "draft",
            "invoice_draft",
            given=given,
            lines={"invoice_draft_line": [line]},
        )
    with cast.staff("desk", BY_HAND) as ctx:
        act(ctx, held, f"{key}:issue", "draft", "invoice_draft", "issue")
    paid = {
        "amount": "215.00",
        "paid_on": datetime.now(UTC).date().isoformat(),
        "paid_into": "not known",
        "reference": f"R-{held.run[:8]}",
    }
    account = UUID(held.ids["account_of_customer"])
    with cast.staff("finance", FINANCE) as ctx:
        carry_out(
            ctx,
            BillingAccount,
            "record_payment",
            account,
            key=f"{key}:paid",
            values=paid,
        )
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == 0, "one is still owed"
    with pytest.raises(ActionRefused) as said:
        with cast.staff("finance", FINANCE) as ctx:
            carry_out(
                ctx,
                BillingAccount,
                "record_payment",
                account,
                key=f"{key}:again",
                values=paid,
            )
    assert said.value.word is not None
    assert said.value.word.message_id.endswith(("paid_twice", "reference_used"))
