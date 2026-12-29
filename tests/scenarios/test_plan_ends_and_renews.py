"""A prepaid plan runs out; the customer says in their portal that they sent
money by transfer, staff match it to the bank line, and the plan renews.
Charging is switched on and the charge is the run's. What
the renewal needs is read on the service before it. Paying ahead is
test_prepaid_buys_ahead; the reminder is test_prepaid_top_up. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_banking.customer_accounts import RIGHT as CUSTOMER_DETAILS
from dotmac_banking.models import BankStatement, BankStatementLine
from dotmac_billing.portal_payments import transfer_account
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.commands import Key
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_services import ports
from dotmac_services.models import ServiceInstance
from sqlalchemy import select

from tests.scenarios.books import open_ahead
from tests.scenarios.charging_pressed import periods, run_charges, waiting_is_paid
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.portal_person import press_with_file
from tests.scenarios.queued import money_settles
from tests.scenarios.roles import (
    FINANCE,
    SETUP,
    SLIP_DESK,
    TREASURY,
    of,
)
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import PRICE, money
from tests.scenarios.statement_file import statement_loaded

PROOF = b"%PDF-1.4\n% a made-up transfer slip\nstartxref\n0\n%%EOF\n"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _switch(ctx, domain: str, key: str) -> None:  # type: ignore[no-untyped-def]
    upsert_by_key(ctx.db, SettingDomain(domain), key, "true", tenant_id=ctx.tenant_id)


@pytest.mark.journey("J22")
def test_a_plan_runs_out_and_the_customer_renews_it(
    cast: Cast, reaches_nobody: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    service = paying_customer(cast, held, key, by_run=True)
    with cast.staff("setup", SETUP) as ctx:
        # the walk charges again 32 days ahead
        open_ahead(ctx, held, 33, f"{key}:ahead")
    account = UUID(held.ids["account_of_customer"])
    reference = f"PAY-{held.run[:10]}"

    def stands(revenue: Decimal) -> None:
        with cast.staff("finance", FINANCE) as ctx:
            assert balance(ctx, held.ids["account:revenue"]) == revenue
            assert (
                balance(ctx, held.ids["account:receivable"]) == 0
            ), "a prepaid customer owes nothing"

    run_charges(cast, later=timedelta(days=32))
    _, second = periods(cast, held)
    assert second.state == "waiting", f"a period was charged with no money: {second}"
    stands(-Decimal(PRICE))
    cast.run_job("services", "run_services")

    # the company's account, offered to customers
    treasury = TREASURY | {"banking.account.change_number", CUSTOMER_DETAILS}
    with cast.staff("treasury", treasury) as ctx:
        given = {
            "currency_code": "NGN",
            "cash_account_ref": held.ids["account:cash"],
        }
        make(ctx, held, f"{key}:bank", "bank", "bank_account", given=given)
    bank = UUID(held.ids["bank"])
    model = kind("bank_account").model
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
        with cast.staff("treasury", treasury) as ctx:
            carry_out(ctx, model, step, bank, key=f"{key}:{step}", values=values)

    with cast.staff("finance", FINANCE) as ctx:
        party = ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id
    sent = {
        "amount_sent": PRICE,
        "reference": reference,
        "proof": "made-up-proof",
        "sent_on": today,
        "sent_from": "Made-up Bank",
    }
    with cast.outside("customer", party) as ctx, pytest.raises(ActionRefused):
        transfer_account(ctx, account, key=Key("form", "off"), values=sent)
    with cast.staff("finance", FINANCE) as ctx:
        _switch(ctx, "money_flows", "customers_pay_in_portal")
    with cast.outside("customer", party) as ctx:
        done = press_with_file(
            ctx,
            kind("billing_account").code,
            account,
            "pay_by_transfer",
            "proof",
            PROOF,
            set_amount_sent=PRICE,
            set_reference=reference,
            set_sent_on=today,
            set_sent_from="Made-up Bank",
        )
        assert done.status_code == 303, bytes(done.body).decode()

    # the bank line arrives and the cashier matches the customer's proof to it
    statement_loaded(
        cast,
        bank,
        f"S-{held.run[:8]}",
        [(today, reference, f"Transfer {reference}", money(PRICE).amount)],
        opening=money("0.00").amount,
        closing=money(PRICE).amount,
    )
    with cast.staff("cashier", of(SLIP_DESK)) as ctx:
        line = ctx.db.scalars(
            select(BankStatementLine.id)
            .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
            .where(BankStatement.account_id == bank)
        ).one()
        held.ids["slip"] = str(
            ctx.db.scalars(select(kind("transfer_slip").model.id)).one()
        )
        act(
            ctx,
            held,
            f"{key}:approve",
            "slip",
            "transfer_slip",
            "approve",
            values={"line": str(line)},
        )
    money_settles(cast)
    cast.run_job("services", "run_services")
    _, second = periods(cast, held)
    assert second.invoice_id and second.state != "waiting", second
    stands(-2 * Decimal(PRICE))
    run_charges(cast, later=timedelta(days=32))
    waiting_is_paid(cast)
    stands(-2 * Decimal(PRICE))

    with cast.staff("desk", FINANCE | {"services.service.read"}) as ctx:
        row = ctx.db.get(ServiceInstance, service)
        assert "not_paid" not in (row.why_off or ""), "paid, and still off"


@pytest.mark.journey("J22")
def test_the_renewal_is_read_before_it_comes(cast: Cast, reaches_nobody: None) -> None:
    held = Held()
    paying_customer(cast, held, f"walk:{held.run}", by_run=True)
    subscription = UUID(held.ids["subscription"])
    said = getattr(ports, "renewal_said", None)
    assert said is not None, "the renewal line is not here (build/portal-requests)"
    with cast.staff("finance", FINANCE) as ctx:
        assert not said(ctx.db, ctx.tenant_id, subscription), "said while off"
        _switch(ctx, "subscriptions_renewal_line", "portal_renewal_line")
        assert said(ctx.db, ctx.tenant_id, subscription), "nothing is said"
