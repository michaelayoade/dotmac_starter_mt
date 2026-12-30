"""A line left to a person and the day it is billed from. Expectations by hand:
July, 1 to 31, asked in advance. Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from dotmac_kernel.list_action import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import bill_on, charges

from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()


def _at(month: int, day: int = 1) -> datetime:
    return datetime(2026, month, day, tzinfo=UTC)


def _row(**values: object) -> SimpleNamespace:
    row = {
        "contract_version_id": uuid.uuid4(),
        "contract_line_key": uuid.uuid4(),
        "number": 1,
        "starts_at": _at(7),
        "ends_at": _at(8),
        "due_at": _at(7),
        "credit_at": _at(7, 10),
        "credit_left": True,
    }
    return SimpleNamespace(**(row | values))


@pytest.mark.parametrize(
    ("state", "ends", "credit_at", "floor"),
    [
        # bounced on 10 July: 1 to 9 July are billed as used days
        ("taken_back", _at(7), _at(7, 10), date(2026, 7, 10)),
        # a credit note: July stays given
        ("taken_back", _at(8), _at(7, 10), date(2026, 8, 1)),
        # bounced on 10 August: the whole of July was used, no more
        ("taken_back", _at(7), _at(8, 10), date(2026, 8, 1)),
        # voided and never answered: nothing is billed
        ("withdrawn", _at(8), _at(7, 10), date(2026, 7, 1)),
    ],
    ids=["bounce", "credit note", "bounce after the month", "voided"],
)
def test_what_is_already_billed(monkeypatch, state, ends, credit_at, floor) -> None:
    standing = SimpleNamespace(state=state, starts_at=_at(7), ends_at=ends)
    monkeypatch.setattr(
        bill_on, "line_state", stand_in(bill_on.line_state, lambda *a: standing)
    )
    monkeypatch.setattr(bill_on, "company_day", lambda db, t, at: at.date())
    row = _row(credit_at=credit_at)
    assert bill_on.billed_until(None, TENANT, row) == (date(2026, 7, 1), floor)


def _press(monkeypatch, day: date, rows: list):
    contract = SimpleNamespace(
        id=uuid.uuid4(), status="active", not_charged="needs_a_look", end_owed=False
    )
    added: list = []
    monkeypatch.setattr(
        bill_on,
        "waiting",
        stand_in(bill_on.waiting, lambda *a: [(contract, r) for r in rows]),
    )
    monkeypatch.setattr(
        bill_on,
        "billed_until",
        stand_in(
            bill_on.billed_until, lambda *a: (date(2026, 7, 1), date(2026, 7, 10))
        ),
    )
    monkeypatch.setattr(
        bill_on, "company_midnight", lambda db, t, d: _at(d.month, d.day)
    )
    monkeypatch.setattr(bill_on, "write_audit_event", lambda *a, **k: None)
    db = SimpleNamespace(
        scalars=lambda *a: SimpleNamespace(one_or_none=lambda: contract),
        add=added.append,
        flush=lambda: None,
    )
    ctx = SimpleNamespace(db=db, tenant_id=TENANT, actor_id=str(uuid.uuid4()))
    bill_on.bill_on(ctx, contract.id, {"from_day": day, "why": "agreed"})
    return contract, added


def test_from_the_tenth_a_period_of_no_length_is_kept(monkeypatch) -> None:
    row = _row()
    contract, added = _press(monkeypatch, date(2026, 7, 10), [row])
    [kept] = added
    assert (kept.number, kept.starts_at, kept.ends_at) == (2, _at(7, 10), _at(7, 10))
    assert kept.free and not row.credit_left
    assert contract.not_charged is None


@pytest.mark.parametrize(
    ("day", "rows"),
    [(date(2026, 7, 9), [_row()]), (date(2026, 7, 10), [])],
    ids=["a day already billed", "pressed a second time"],
)
def test_no_day_is_billed_twice(monkeypatch, day, rows) -> None:
    with pytest.raises(ActionRefused):
        _press(monkeypatch, day, rows)


def test_a_period_of_no_length_gives_nothing() -> None:
    kept = charges._Free(_at(7, 10), _at(7, 10))
    assert charges._never_came_in(kept)
    assert not charges._never_came_in(charges._Free(_at(7), _at(8)))


def test_a_paid_add_on_stays_while_it_waits_to_be_billed_again(monkeypatch) -> None:
    patch_charges(monkeypatch, "_setting", lambda *a: True)
    last = SimpleNamespace(free=False, ask_again=True)
    patch_charges(monkeypatch, "_asked", lambda *a: [last])
    assert charges.add_on_on(None, TENANT, uuid.uuid4(), uuid.uuid4(), _at(7))
