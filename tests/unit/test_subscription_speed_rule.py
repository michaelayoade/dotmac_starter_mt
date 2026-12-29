"""The speed a service should have: the plan and its paid extras."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import charges, speeds

from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()


def _plan(down: int, up: int) -> SimpleNamespace:
    return SimpleNamespace(
        down_kbps=down,
        up_kbps=up,
        committed_down_kbps=None,
        committed_up_kbps=None,
    )


def _db(*answers):
    """One answer for each query, in the order asked."""
    queue = list(answers)

    def execute(*_a):
        rows = queue.pop(0)
        return SimpleNamespace(all=lambda: rows)

    return SimpleNamespace(execute=execute)


def _day(day: int) -> datetime:
    return datetime(2026, 7, day, tzinfo=UTC)


def _said(monkeypatch, *lines, paid: bool):
    rows = [(plan, add_on, uuid.uuid4()) for plan, add_on in lines]
    monkeypatch.setattr(
        speeds, "add_on_on", stand_in(speeds.add_on_on, lambda *a: paid)
    )
    monkeypatch.setattr(speeds, "_held_plan", lambda db, t, v, key, plan: plan)
    db = _db([(uuid.uuid4(), _day(1))], rows)
    return speeds.speeds_of(db, TENANT, uuid.uuid4(), _day(10))


@pytest.mark.parametrize(("paid", "down"), [(False, 20_000), (True, 50_000)])
def test_a_faster_extra_counts_only_once_paid(monkeypatch, paid, down) -> None:
    said = _said(
        monkeypatch,
        (_plan(20_000, 10_000), False),
        (_plan(50_000, 25_000), True),
        paid=paid,
    )
    assert said.down_kbps == down


def test_the_order_of_the_lines_changes_nothing(monkeypatch) -> None:
    lines = [(_plan(50_000, 5_000), True), (_plan(20_000, 10_000), False)]
    for turned in (lines, lines[::-1]):
        said = _said(monkeypatch, *turned, paid=True)
        assert (said.down_kbps, said.up_kbps) == (50_000, 10_000)


def test_a_slower_extra_never_slows_the_plan(monkeypatch) -> None:
    said = _said(
        monkeypatch,
        (_plan(20_000, 10_000), False),
        (_plan(1_000, 1_000), True),
        paid=True,
    )
    assert (said.down_kbps, said.up_kbps) == (20_000, 10_000)


@pytest.mark.parametrize(("day", "newer"), [(9, False), (10, True), (11, True)])
def test_terms_written_ahead_wait_for_their_day(day, newer) -> None:
    old, new = uuid.uuid4(), uuid.uuid4()
    db = _db([(new, _day(10)), (old, _day(1))])
    held = speeds._terms_at(db, TENANT, uuid.uuid4(), _day(day))
    assert held == (new if newer else old)


def test_before_the_first_terms_begin_those_are_the_ones() -> None:
    first = uuid.uuid4()
    db = _db([(first, _day(20))])
    assert speeds._terms_at(db, TENANT, uuid.uuid4(), _day(2)) == first


@pytest.mark.parametrize(
    ("after_use", "state", "money_went_back", "on"),
    [
        (True, "needs_a_look", False, True),
        (True, "withdrawn", False, True),
        (True, "taken_back", False, True),
        (False, "taken_back", False, True),
        (False, "taken_back", True, False),
        (False, "withdrawn", False, False),
        (False, "waiting", False, False),
        (False, "paid", False, True),
    ],
)
def test_an_extra_is_not_taken_away_while_nothing_is_owed(
    monkeypatch, after_use, state, money_went_back, on
) -> None:
    last = SimpleNamespace(free=False, ask_again=False)
    said = SimpleNamespace(state=state, money_went_back=money_went_back)
    patch_charges(monkeypatch, "_setting", lambda *a: True)
    patch_charges(monkeypatch, "_asked", lambda *a: [last])
    patch_charges(monkeypatch, "line_state", lambda *a: said)
    patch_charges(monkeypatch, "needs_period", lambda *a: after_use)
    contract = SimpleNamespace(billing_account_id=uuid.uuid4())
    db = SimpleNamespace(get=lambda *a: contract)
    assert charges.add_on_on(db, TENANT, uuid.uuid4(), uuid.uuid4(), _day(7)) is on


def test_terms_replaced_in_their_first_second_never_run() -> None:
    """At exactly the start, the replacing terms hold, as the charge says."""
    written, replacing = uuid.uuid4(), uuid.uuid4()
    rows = [(replacing, _day(10).replace(second=1)), (written, _day(10))]
    held = speeds._terms_at(_db(rows), TENANT, uuid.uuid4(), _day(10))
    assert held == replacing
