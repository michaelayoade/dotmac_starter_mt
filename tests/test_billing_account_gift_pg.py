"""Giving an account a customer, and the way back, against PostgreSQL.

What the database itself holds. Customers is stood in for. Made-up figures.
Not run yet.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from dotmac_billing import account_gift, account_holder, customers_link, models
from dotmac_billing.account_terms import (
    RecordAccountTermsV1,
    record_account_terms,
)
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.money_commands import ChangeGift, GiveCustomer
from sqlalchemy import column, select, table, text, update
from sqlalchemy.exc import DBAPIError

from tests.money_flows_fixtures import BASE, new_scope, seed_default_terms, session
from tests.past_the_orm import write_past_the_orm
from tests.test_billing_command_repeats_pg import (
    ACTOR,
    _invoice,
    _new_account,
    _paid_in,
    scratch,
)

__all__ = ["scratch"]  # the database of the repeat cases, a module fixture


@pytest.fixture(autouse=True)
def a_customer_is_there(monkeypatch):
    monkeypatch.setattr(
        account_holder,
        "customer_names",
        lambda db, tenant_id, ids: dict.fromkeys(ids, ("A Customer", "C-1")),
    )


def _given(db, scope, *, account=None, sees_earlier=False):
    account = account or _new_account(db, scope)
    account.holder_name, account.holder_address = "Before", "1 A Street"
    db.flush()
    customer = uuid4()
    account_holder.give_customer(
        db,
        scope,
        GiveCustomer(account.id, customer, "made up", sees_earlier=sees_earlier),
    )
    return account, customer


def _back(account):
    return ChangeGift(account.id, "made up", by=uuid4())


def test_with_nothing_added_it_goes_back_as_it_was_and_only_once(scratch) -> None:
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        account, _ = _given(db, scope)
        account_gift.take_back(db, scope, _back(account))
        assert account.customer_id is None
        assert (account.holder_name, account.holder_address) == (
            "Before",
            "1 A Street",
        )
        with pytest.raises(BillingRuleViolation, match="not given"):
            account_gift.take_back(db, scope, _back(account))


@pytest.mark.parametrize("event", ["invoice", "payment", "terms"])
def test_anything_added_keeps_it_also_when_dated_before_the_gift(
    scratch, event
) -> None:
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        seed_default_terms(db, scope, contract_type="postpaid")
        account, _ = _given(db, scope)
        if event == "invoice":
            _invoice(db, scope, account)  # issued at BASE, long before the gift
        elif event == "payment":
            _paid_in(db, scope, account)
        else:
            record_account_terms(
                db,
                command=RecordAccountTermsV1(
                    scope=scope,
                    billing_account_id=account.id,
                    effective_from=BASE + timedelta(days=1),
                    actor_ref=ACTOR,
                    reason="made up",
                    contract_type="prepaid",
                ),
            )
        with pytest.raises(BillingRuleViolation, match="since it was given"):
            account_gift.take_back(db, scope, _back(account))


def test_the_database_takes_no_customer_without_a_gift(scratch) -> None:
    scope = new_scope(scratch)
    row = models.BillingAccount
    with session(scratch, scope) as db:
        account = _new_account(db, scope)
        with pytest.raises(DBAPIError, match="only with a gift"), db.begin_nested():
            db.execute(
                update(row).where(row.id == account.id).values(customer_id=uuid4())
            )
        account, _ = _given(db, scope, account=account)
        with pytest.raises(DBAPIError, match="keeps its customer"), db.begin_nested():
            db.execute(
                update(row).where(row.id == account.id).values(customer_id=uuid4())
            )


def test_the_database_says_when_it_was_given_and_what_stood_there(scratch) -> None:
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        account, _ = _given(db, scope)
        gift = account_gift.open_gift(db, scope.tenant_id, account.id)
        db.refresh(gift)
        assert gift.footprint["payments"] == 0
        for change in (
            "given_at = now()",
            "footprint = '{}'",
            "sees_earlier = true",
            "holder_name = 'Another'",
        ):
            with pytest.raises(DBAPIError, match="only narrows"), db.begin_nested():
                write_past_the_orm(
                    db,
                    text(
                        f"UPDATE mod_billing.account_gifts SET {change} "  # noqa: S608
                        "WHERE id = :id"
                    ),
                    {"id": gift.id},
                )


def test_what_the_customer_sees_of_old_records_after_a_gift(scratch) -> None:
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        account = _new_account(db, scope)
        old = _invoice(db, scope, account)
        db.commit()
    with session(scratch, scope) as db:
        account = db.get(models.BillingAccount, account.id)
        _, customer = _given(db, scope, account=account)
        db.commit()
    with session(scratch, scope) as db:
        new = _invoice(db, scope, account)
        reached = table("reached", column("id"), column("since"))
        accounts = (
            select(
                text(f"'{customer}'::uuid AS id"), text("NULL::timestamptz AS since")
            )
        ).subquery(reached.name)
        seen = {
            found
            for part in customers_link._accounts_of_customers(accounts)
            for found in db.scalars(part)
        }
        assert new.id in seen
        # the account is theirs (they pay and add money there); what was on it
        # before is not
        assert account.id in seen and old.id not in seen
        hidden = account_gift.invoices_kept_from_customer
        assert hidden(db, scope.tenant_id, account.id) == {old.id}
