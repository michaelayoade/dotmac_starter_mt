"""Unused money on chosen invoices. Made-up figures, by hand: 120.00 unused, two
invoices of 120.00 (100.00 and tax) and 60.00 (50.00 and tax), the smaller dated
first: 60.00 goes on it, 60.00 on the other, which stays 60.00 open.

Written, not run.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from dotmac_billing import service, spread_chosen
from dotmac_kernel import commands as road
from dotmac_kernel.lists import ActionRefused

from tests.money_flows_fixtures import (
    BASE,
    new_scope,
    scratch_database,
    seed_invoice,
    session,
    unrestricted,
)
from tests.test_billing_actions_month_pg import _ctx
from tests.test_billing_command_repeats_pg import _account, _paid_in


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


@pytest.fixture(autouse=True)
def everyone_may(monkeypatch):
    monkeypatch.setattr(road, "_permitted", lambda *args: True)


def _open(db, scope, invoice) -> Decimal:
    return service._document_outstanding(db, scope=scope, document=invoice)


def test_oldest_first_and_never_more_than_is_open(scratch) -> None:
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        account = _account(db, scope)
        _paid_in(db, scope, account)
        newer = seed_invoice(db, scope, account, net="100.00", issued_at=BASE)
        older = seed_invoice(
            db, scope, account, net="50.00", issued_at=BASE - timedelta(days=5)
        )
        chosen = [newer.id, older.id, newer.id]  # named twice counts once
        spread_chosen.chosen_works(_ctx(db, scope), account.id, chosen)
        assert _open(db, scope, older) == Decimal("60")  # only shown
        spread_chosen.use_on_chosen(_ctx(db, scope), account.id, chosen)
        assert _open(db, scope, older) == Decimal(0)
        assert _open(db, scope, newer) == Decimal("60")
        db.commit()
    assert unrestricted(scratch, scope, account.id) == Decimal(0)


def test_another_accounts_invoice_is_refused(scratch) -> None:
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        account, other = _account(db, scope), _account(db, scope)
        _paid_in(db, scope, account)
        theirs = seed_invoice(db, scope, other, net="10.00", issued_at=BASE)
        with pytest.raises(ActionRefused):
            spread_chosen.use_on_chosen(_ctx(db, scope), account.id, [theirs.id])
