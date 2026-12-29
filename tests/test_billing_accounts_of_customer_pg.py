"""Every account of a customer is found, however its reference was built.
Accounts are opened by the real function."""

from uuid import uuid4

import pytest
from dotmac_billing import accounts_of_same_holder
from dotmac_billing.service import create_billing_account
from dotmac_money_flows import accounts_of

from tests.money_flows_fixtures import new_scope, scratch_database, session


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


def test_two_accounts_and_a_second_currency_are_all_found(scratch) -> None:
    scope, customer = new_scope(scratch), uuid4()
    with session(scratch, scope) as db:
        made = [
            create_billing_account(
                db,
                scope=scope,
                external_account_ref=ref,
                currency=code,
                minor_units=2,
                customer_id=customer,
            ).id
            for ref, code in (
                (f"customer:{customer}", "NGN"),
                (f"customer:{customer}:2", "NGN"),
                (f"customer:{customer}:3", "USD"),
            )
        ]
        alone = create_billing_account(
            db,
            scope=scope,
            external_account_ref=str(uuid4()),
            currency="NGN",
            minor_units=2,
        ).id
        db.commit()
    with session(scratch, scope) as db:
        found = accounts_of(db, scope.tenant_id, customer)
        assert [code for _, code in found] == ["NGN", "NGN", "USD"]
        assert [account for account, _ in found] == made
        same = accounts_of_same_holder(db, scope=scope, billing_account_id=made[1])
        assert same == found
        assert accounts_of_same_holder(db, scope=scope, billing_account_id=alone) == (
            (alone, "NGN"),
        )
