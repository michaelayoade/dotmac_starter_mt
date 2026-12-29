"""Pay as you go, from the customer's side: charging is switched on, they are
warned before their paid time ends, the line is cut once they were told the full
days before, they add money by bank transfer from their portal, the waiting
period is charged from it, the line comes back and they are told. The mail
server and the sign-in server are made up, and only the runs are told it is
later. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.models import BillingAccount
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_subscriptions import stop_warnings
from dotmac_subscriptions.settings import PREPAID_AFTER_DAYS
from sqlalchemy import select

from tests.scenarios.bank_offered import line_arrives, offer_the_bank
from tests.scenarios.charging_pressed import (
    later_by,
    periods,
    prepaid_customer,
    stop_after_the_days,
    told,
    warned_and_unpaid,
)
from tests.scenarios.equipment import StandIn, login_for, on, run, sends_to
from tests.scenarios.journey import Held, act, kind
from tests.scenarios.outgoing_mail import MailServer, mail_server
from tests.scenarios.people import Cast, balance
from tests.scenarios.portal_person import press_with_file
from tests.scenarios.queued import money_settles
from tests.scenarios.roles import FINANCE, SETUP, SLIP_DESK, of
from tests.scenarios.selling import PRICE
from tests.scenarios.service_of import make_service

PROOF = b"%PDF-1.4\n% a made-up transfer slip\nstartxref\n0\n%%EOF\n"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J35")
@pytest.mark.journey("J22")
def test_a_prepaid_customer_runs_out_and_tops_up(
    cast: Cast, database: dict[str, str], reaches_nobody: None
) -> None:
    with mail_server(cast, database, reaches="test") as mail:
        _walk(cast, mail)


def _walk(cast: Cast, mail: MailServer) -> None:
    held = Held()
    key = f"walk:{held.run}"
    address = f"prepaid-{held.run[:8]}@example.com"
    far = StandIn()
    prepaid_customer(cast, held, key, address)
    sends_to(cast, held, key, "radius-1")
    service = make_service(cast, held, key)
    cast.run_job("services", "run_services")
    username = login_for(cast, held, key, service)
    run(cast, far)
    assert on(far.logins(username)[-1]), "paid, and not on at the server"

    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            PREPAID_AFTER_DAYS.domain,
            PREPAID_AFTER_DAYS.key,
            "30",
            tenant_id=ctx.tenant_id,
        )
        party = ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id

    # warned, and the next period is due with no money
    warned_and_unpaid(cast, held, mail, address)
    cast.run_job("services", "run_services")
    run(cast, far)
    assert on(far.logins(username)[-1]), "cut before the full days had passed"
    stop_after_the_days(cast, mail)
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:revenue"]) == -Decimal(PRICE)
        assert balance(ctx, held.ids["account:receivable"]) == 0
    cast.run_job("services", "run_services")
    run(cast, far)
    assert not on(far.logins(username)[-1]), "not paid, and still on"

    # the customer adds money by bank transfer, from their own portal
    bank = offer_the_bank(cast, held, key)
    reference = f"PAY-{held.run[:10]}"
    with cast.staff("finance", FINANCE) as ctx:
        account = ctx.db.get(BillingAccount, UUID(held.ids["account_of_customer"]))
        account_id, code = account.id, kind("billing_account").code
        today = ctx.now.date().isoformat()
    with cast.outside("customer", party, address) as ctx:
        made = press_with_file(
            ctx,
            code,
            account_id,
            "pay_by_transfer",
            "proof",
            PROOF,
            set_amount_sent=PRICE,
            set_reference=reference,
            set_sent_from="Made-up Bank",
            set_sent_on=today,
        )
        assert made.status_code == 303, bytes(made.body).decode()
    line = line_arrives(cast, held, key, bank, reference, PRICE)
    with cast.staff("cashier", of(SLIP_DESK)) as ctx:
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
    run(cast, far)
    assert on(far.logins(username)[-1]), "paid, and not on again"
    _, second = periods(cast, held)
    assert second.invoice_id and second.state != "waiting", second
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:revenue"]) == -2 * Decimal(PRICE)
        assert balance(ctx, held.ids["account:receivable"]) == 0

    # after the renewal day they are told it renewed
    with planted(stop_warnings, "datetime", later_by(timedelta(days=33))):
        cast.run_job("subscriptions", "tell_prepaid_after")
        told(cast, mail, address, "subscriptions.prepaid_renewed")
