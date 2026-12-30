"""D-572 and D-577: whose terms answer, and from when.

PostgreSQL, tenant plane. Needs ``TEST_DATABASE_URL`` (skips otherwise).
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from dotmac_billing import BillingRuleViolation, get_effective_account_terms
from dotmac_billing.account_terms import record_account_terms, record_default_terms
from sqlalchemy import func, select

from tests.test_billing_account_terms_postgres import (
    _account,
    _default,
    _plane,
    _terms,
)
from tests.test_billing_isolation import _session

_ALL = {
    "contract_type": "prepaid",
    "period": "monthly",
    "postpaid_billing_timing": "period_start",
    "postpaid_grace": timedelta(0),
}


def _now(session):
    return session.scalar(select(func.clock_timestamp()))


def _read(session, scope, account, at):
    return get_effective_account_terms(
        session, scope=scope, account_id=account.id, at=at
    )


def test_an_account_that_says_all_its_terms_needs_no_default():
    with _plane("tenant") as (_admin, url, scope):
        with _session(url, scope) as session:
            account = _account(session, scope)
            starts = _now(session) + timedelta(seconds=1)
            record_account_terms(
                session, command=_terms(scope, account.id, starts, **_ALL)
            )
            session.commit()
            terms = _read(session, scope, account, starts)
            assert (terms.period.value, terms.period.source) == ("monthly", "customer")


def test_an_account_that_says_only_its_contract_still_needs_the_default():
    with _plane("tenant") as (_admin, url, scope):
        with _session(url, scope) as session:
            account = _account(session, scope)
            starts = _now(session) + timedelta(seconds=1)
            record_account_terms(
                session,
                command=_terms(scope, account.id, starts, contract_type="prepaid"),
            )
            session.commit()
            with pytest.raises(BillingRuleViolation) as refused:
                _read(session, scope, account, starts)
            assert refused.value.code == "billing.terms_default_missing"


def test_on_the_opening_day_the_own_terms_count_before_they_start():
    with _plane("tenant") as (_admin, url, scope):
        with _session(url, scope) as session:
            record_default_terms(
                session,
                command=_default(
                    scope,
                    _now(session) + timedelta(seconds=1),
                    contract_type="prepaid",
                ),
            )
            account = _account(session, scope)
            starts = _now(session) + timedelta(seconds=2)
            record_account_terms(
                session,
                command=_terms(scope, account.id, starts, contract_type="postpaid"),
            )
            session.commit()
            # the order was made a moment before the account
            earlier = starts - timedelta(minutes=5)
            terms = _read(session, scope, account, earlier)
            assert terms.contract_type.value == "postpaid"
            assert terms.at == earlier


def test_terms_agreed_for_a_later_day_do_not_reach_back():
    with _plane("tenant") as (_admin, url, scope):
        with _session(url, scope) as session:
            record_default_terms(
                session,
                command=_default(
                    scope,
                    _now(session) + timedelta(seconds=1),
                    contract_type="prepaid",
                ),
            )
            session.commit()
            account = _account(session, scope)
            later = _now(session) + timedelta(days=40)
            record_account_terms(
                session,
                command=_terms(scope, account.id, later, contract_type="postpaid"),
            )
            session.commit()
            terms = _read(session, scope, account, _now(session) + timedelta(seconds=2))
            assert terms.contract_type.value == "prepaid"
