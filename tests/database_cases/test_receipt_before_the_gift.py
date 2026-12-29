"""D-1060: money paid before an account was given to a customer, recorded after.
Written, never run.

FOR THE HEAD WITH build/receipt-owner-2 b4b911597; fails before that repair.

The rule: a payment made on an earlier day than the gift is from before it,
whenever it was typed in. "Send receipt" is refused, so the new customer is
never told that they paid it. The control: money paid on the day of the gift or
later is theirs.

Modules: billing, customers, accounting. Nothing is stood in.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_billing.accounts import open_own_account
from dotmac_billing.models import BillingAccount, ConfirmedSettlement
from dotmac_kernel import role_rights
from sqlalchemy import select

from tests.database_cases.paid_into import Company, company_with_banks, pay
from tests.database_cases.shared import every_right, needs
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.roles import OPEN_CUSTOMER
from tests.scenarios.selling import _customer


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("billing", "customers", "accounting")


def _given(cast: Cast) -> tuple[Company, str, frozenset[str]]:
    """An account held in a name alone, given today to a customer."""
    admin = every_right(cast)
    company = company_with_banks(cast)
    person = cast.person(admin)
    with cast.staff(admin, frozenset()) as ctx:
        rights = role_rights.held_codes(ctx.db, ctx.tenant_id, person)
    theirs = Held()
    with cast.staff("setup", frozenset(OPEN_CUSTOMER)) as ctx:
        _customer(ctx, theirs, f"{company.key}:new")
    with cast.staff(admin, rights) as ctx:
        account = open_own_account(
            ctx, "Made-up Holder", None, "prepaid", f"{company.key}:own"
        )
    company.held.ids["account_of_customer"] = str(account)
    with cast.staff(admin, rights) as ctx:
        carry_out(
            ctx,
            BillingAccount,
            "give_customer",
            account,
            key=f"{company.key}:give",
            values={
                "customer": theirs.ids["customer"],
                "sees_earlier": "",
                "why": "Made-up reason",
            },
        )
    return company, admin, rights


def _send(
    company: Company, admin: str, rights: frozenset[str], reference: str, paid_on: str
) -> str:
    """The payment recorded now, paid on that day, then "Send receipt": what
    refused it, or ""."""
    cast = company.cast
    with cast.staff(admin, rights) as ctx:
        pay(company, ctx, "40.00", reference, on=paid_on)
    with cast.staff(admin, rights) as ctx:
        found: UUID = ctx.db.scalars(
            select(ConfirmedSettlement.id).where(
                ConfirmedSettlement.tenant_id == ctx.tenant_id,
                ConfirmedSettlement.source_settlement_key == reference,
            )
        ).one()
    try:
        with cast.staff(admin, rights) as ctx:
            carry_out(
                ctx,
                ConfirmedSettlement,
                "send",
                found,
                key=f"{company.key}:send:{reference}",
            )
    except Exception as refusal:  # the words are what is asked
        return str(refusal)
    return ""


def test_paid_before_the_gift_and_typed_after_is_not_sent(cast: Cast) -> None:
    company, admin, rights = _given(cast)
    yesterday = (datetime.now(UTC).date() - timedelta(days=1)).isoformat()
    said = _send(company, admin, rights, "late-1", yesterday)
    assert "before_given" in said, said or "a receipt went to the new customer"


def test_paid_on_the_day_of_the_gift_is_theirs(cast: Cast) -> None:
    company, admin, rights = _given(cast)
    said = _send(company, admin, rights, "new-1", datetime.now(UTC).date().isoformat())
    assert said == "", said
