"""A new price for running services: the sums and the rules that need no
database. Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import price_changes


def _line(percent=None, amount="0"):
    return SimpleNamespace(
        quantity=Decimal(1),
        discount_percent=None if percent is None else Decimal(percent),
        discount_amount=Decimal(amount),
    )


def test_a_discount_in_percent_is_worked_out_again() -> None:
    half = _line("50", "7500")
    assert price_changes.discount_at(half, Decimal(17000), 2) == Decimal("8500.00")
    assert price_changes.discount_at(_line(amount="500"), Decimal(17000), 2) == 500


@pytest.mark.parametrize(("ends_at", "known"), [(None, False), (True, True)])
def test_paid_in_advance_changes_only_after_the_paid_time(
    monkeypatch, ends_at, known
) -> None:
    paid_until = datetime(2027, 3, 5, tzinfo=UTC)
    monkeypatch.setattr(
        price_changes,
        "asked_until",
        stand_in(price_changes.asked_until, lambda *a: None),
    )
    monkeypatch.setattr(
        price_changes,
        "company_midnight",
        stand_in(
            price_changes.company_midnight, lambda *a: datetime(2027, 3, 1, tzinfo=UTC)
        ),
    )
    monkeypatch.setattr(
        price_changes,
        "_asked",
        stand_in(
            price_changes._asked,
            lambda *a: [SimpleNamespace(period_index=None, moved_days=0)],
        ),
    )
    monkeypatch.setattr(
        price_changes,
        "line_state",
        stand_in(
            price_changes.line_state,
            lambda *a: SimpleNamespace(ends_at=paid_until if ends_at else None),
        ),
    )
    found = price_changes.boundary(
        None,
        SimpleNamespace(tenant_id=uuid.uuid4(), counts_from=None),
        SimpleNamespace(starts_at=datetime(2027, 1, 5, tzinfo=UTC)),
        uuid.uuid4(),
        date(2027, 3, 1),
    )
    assert found == (paid_until if known else None)


@pytest.mark.parametrize("line", [0, 1], ids=["the earlier line", "the add-on"])
def test_paid_in_advance_one_lines_period_does_not_hold_anothers(
    monkeypatch, line
) -> None:
    """Two lines on other days: each changes where its own paid time ends."""
    ends = [datetime(2027, 4, 5, tzinfo=UTC), datetime(2027, 4, 20, tzinfo=UTC)]
    keys = [uuid.uuid4(), uuid.uuid4()]
    rows = {
        key: SimpleNamespace(period_index=None, moved_days=0, ends_at=end)
        for key, end in zip(keys, ends, strict=True)
    }
    monkeypatch.setattr(price_changes, "_asked", lambda db, t, key: [rows[key]])
    monkeypatch.setattr(
        price_changes,
        "line_state",
        lambda db, t, row: SimpleNamespace(ends_at=row.ends_at),
    )
    monkeypatch.setattr(
        price_changes,
        "company_midnight",
        stand_in(
            price_changes.company_midnight, lambda *a: datetime(2027, 4, 1, tzinfo=UTC)
        ),
    )
    found = price_changes.boundary(
        SimpleNamespace(scalars=lambda _q: list(keys)),
        SimpleNamespace(tenant_id=uuid.uuid4(), counts_from=None),
        SimpleNamespace(id=uuid.uuid4(), starts_at=datetime(2027, 1, 5, tzinfo=UTC)),
        keys[line],
        date(2027, 4, 1),
    )
    assert found == ends[line]


@pytest.mark.parametrize(("said", "told"), [(date(2027, 3, 1), ["off"]), (None, [])])
def test_only_somebody_told_is_told_it_does_not_come(monkeypatch, said, told) -> None:
    heard: list[str] = []
    monkeypatch.setattr(
        price_changes, "_SAY", [lambda db, row, what: heard.append(what)]
    )
    row = SimpleNamespace(state="planned", why=None, said_day=said)
    price_changes.withdraw(None, row, "taken back")
    assert (row.state, heard) == ("withdrawn", told)


def test_a_period_already_asked_is_not_asked_again(monkeypatch) -> None:
    """Billed after use: charged this morning, a lower price saved at ten."""
    today = datetime(2027, 3, 1, tzinfo=UTC)
    monkeypatch.setattr(
        price_changes,
        "company_midnight",
        stand_in(price_changes.company_midnight, lambda *a: today),
    )
    monkeypatch.setattr(
        price_changes,
        "asked_until",
        stand_in(
            price_changes.asked_until, lambda *a: datetime(2027, 4, 1, tzinfo=UTC)
        ),  # this month, paid ahead
    )
    monkeypatch.setattr(
        price_changes, "_asked", stand_in(price_changes._asked, lambda *a: [])
    )
    monkeypatch.setattr(
        price_changes,
        "_cadence_from",
        lambda version: version.cadence,
    )
    monkeypatch.setattr(
        price_changes,
        "invoice_period",
        lambda *, cadence, contract_start, index: SimpleNamespace(
            starts_at=datetime(2027, 1 + index, 1, tzinfo=UTC)
        ),
    )
    found = price_changes.boundary(
        None,
        SimpleNamespace(tenant_id=uuid.uuid4(), counts_from=None),
        SimpleNamespace(
            id=uuid.uuid4(),
            starts_at=datetime(2027, 1, 1, tzinfo=UTC),
            cadence=None,
        ),
        uuid.uuid4(),
        date(2027, 3, 1),
    )
    assert found == datetime(2027, 4, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("planned", "ending", "state"),
    [("end", False, "planned"), (None, False, "applied")],
    ids=["an end only planned waits", "taken back, the price comes"],
)
def test_an_end_only_planned_does_not_lose_the_new_price(
    monkeypatch, planned, ending, state
) -> None:
    now = datetime(2027, 4, 1, tzinfo=UTC)
    contract = SimpleNamespace(
        id=uuid.uuid4(), tenant_id=uuid.uuid4(), status="active", planned_step=planned
    )
    old_version = uuid.uuid4()
    row = SimpleNamespace(
        line_key=uuid.uuid4(),
        old_version_id=old_version,
        old_price=Decimal(10),
        new_price=Decimal(9),
        quantity=Decimal(1),
        discount_amount=Decimal(0),
        new_discount=Decimal(0),
        not_before=date(2027, 3, 1),
        told_on=None,
        said_day=None,
        state="planned",
        why=None,
    )
    line = SimpleNamespace(
        price_source="plan_version",
        offer_version_id=old_version,
        unit_price=Decimal(10),
        quantity=Decimal(1),
        discount_amount=Decimal(0),
    )
    found = iter([contract, SimpleNamespace(id=uuid.uuid4()), line, None])
    db = SimpleNamespace(
        scalar=lambda _query: next(found),
        scalars=lambda _query: SimpleNamespace(all=lambda: [row]),
        flush=lambda: None,
    )
    monkeypatch.setattr(price_changes, "company_day", lambda *a: now.date())
    monkeypatch.setattr(
        price_changes, "_setting", stand_in(price_changes._setting, lambda *a: 0)
    )
    monkeypatch.setattr(
        price_changes, "boundary", stand_in(price_changes.boundary, lambda *a: now)
    )
    monkeypatch.setattr(
        price_changes, "_write", stand_in(price_changes._write, lambda *a: None)
    )
    price_changes.apply_contract(db, contract.tenant_id, contract.id, now)
    assert row.state == state
