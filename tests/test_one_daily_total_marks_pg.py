"""`billing.one_daily_total` reads the marks of what was sent or booked here
(D-500, D1, D4). Made-up figures."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from dotmac_billing import models, money_checks
from dotmac_kernel.models import BookingOrderSent
from sqlalchemy import text

from tests.money_flows_fixtures import new_scope, scratch_database, session


@pytest.fixture(scope="module")
def scratch():
    with scratch_database() as urls:
        yield urls


def _mark(db, scope, order_id, part) -> None:
    db.add(
        BookingOrderSent(
            tenant_id=scope.tenant_id, owner="other", order_id=order_id, part=part
        )
    )


def _total(db, scope, number, order_id) -> None:
    db.add(
        models.DailyTotalMade(
            tenant_id=scope.tenant_id,
            number=number,
            day=date(2026, 8, 1),
            currency="NGN",
            content={"members": [["other", "posting", str(order_id), "book"]]},
            checksum="0" * 64,
            made_at=datetime(2026, 8, 2, tzinfo=UTC),
        )
    )


def test_no_total_is_right_only_for_what_went_into_the_books(scratch) -> None:
    check = next(c for c in money_checks.CHECKS if c.code == "billing.one_daily_total")
    in_the_books, lost, twice, once = uuid4(), uuid4(), uuid4(), uuid4()
    scope = new_scope(scratch)
    with session(scratch, scope) as db:
        for order_id in (in_the_books, lost, twice, once):
            _mark(db, scope, order_id, "book")
        _mark(db, scope, in_the_books, "here")
        _mark(db, scope, twice, "here")
        _total(db, scope, 1, once)
        _total(db, scope, 2, twice)
        _total(db, scope, 3, twice)
        db.flush()

        found = db.execute(text(check.sql), {"tenant_id": scope.tenant_id})

        assert sorted(row.record for row in found) == sorted(
            [f"other {lost} book", f"other {twice} book"]
        )
