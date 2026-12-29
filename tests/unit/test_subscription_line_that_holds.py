"""Which line holds after an upgrade lapsed for not paying (D-726). 10,000 to
16,000 on 11 April, the difference never paid; lapsed on the 16th.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from dotmac_subscriptions import charges

from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()
DEAR, CHEAP, CHEAPEST = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def _at(month: int, day: int = 1) -> datetime:
    return datetime(2026, month, day, tzinfo=UTC)


def _change(offer, changed, starts, *, state="applied", back_on=None):
    return SimpleNamespace(
        contract_id=uuid.uuid4(),
        offer_version_id=offer,
        changed_at=changed,
        starts_at=starts,
        state=state,
        back_on=back_on,
    )


def _line(offer):
    return SimpleNamespace(
        contract_line_key=uuid.uuid4(),
        contract_version_id=uuid.uuid4(),
        offer_version_id=offer,
        quantity=1,
        price_source="catalog",
        unit_price=16000,
    )


def _held(monkeypatch, changes, offer, starts, *, agreed=None):
    before = _line(CHEAP)
    before.unit_price = 10000
    db = SimpleNamespace(
        scalars=lambda *a: SimpleNamespace(all=lambda: changes),
        get=lambda *a: SimpleNamespace(starts_at=starts),
    )
    patch_charges(monkeypatch, "_versions", lambda *a: [])
    patch_charges(monkeypatch, "_in_force", lambda *a: SimpleNamespace(id=None))
    patch_charges(monkeypatch, "_line_written", lambda *a: before)
    written = _line(offer)
    if agreed is not None:
        written.price_source, written.unit_price = "agreed", agreed
    return charges.held_instead(db, TENANT, written).offer_version_id


LAPSED = _change(
    DEAR, _at(4, 11), _at(4, 11), state="lapsed", back_on=date(2026, 4, 15)
)


@pytest.mark.parametrize(
    ("changes", "offer", "starts", "holds"),
    [
        # the dear plan, on the terms that run and on a May written ahead
        ([LAPSED], DEAR, _at(4, 11), CHEAP),
        ([LAPSED], DEAR, _at(5), CHEAP),
        # a cheaper plan agreed for May is as written
        ([LAPSED, _change(CHEAPEST, _at(4, 14), _at(5))], CHEAPEST, _at(5), CHEAPEST),
        # bought again on 20 April: from then on it holds
        ([LAPSED, _change(DEAR, _at(4, 20), _at(4, 20))], DEAR, _at(5), DEAR),
        # one that only waited for its money wrote nothing
        ([_change(DEAR, _at(4, 11), _at(4, 11), state="lapsed")], DEAR, _at(5), DEAR),
        # history before the upgrade is as it was
        ([LAPSED], DEAR, _at(3), DEAR),
    ],
    ids=["running", "written ahead", "cheaper", "bought again", "waited", "before"],
)
def test_the_line_that_holds(monkeypatch, changes, offer, starts, holds) -> None:
    assert _held(monkeypatch, changes, offer, starts) == holds


@pytest.mark.parametrize(
    ("day", "told", "gone"),
    [(14, _at(4, 12), False), (16, _at(4, 12), True), (16, None, False)],
)
def test_past_the_stop_day_the_difference_is_not_taken(
    monkeypatch, day, told, gone
) -> None:
    patch_charges(monkeypatch, "company_day", lambda db, t, m: m.date())
    patch_charges(monkeypatch, "_setting", lambda *a: 3)
    patch_charges(monkeypatch, "full_days_since", lambda *a: True)
    change = SimpleNamespace(
        state="applied",
        back_on=date(2026, 4, 15),
        back_told_at=told,
        period_ends_at=_at(5),
    )
    assert charges.past_the_stop(None, TENANT, change, _at(4, day)) is gone


def test_an_agreed_price_for_a_later_day_stays(monkeypatch) -> None:
    """D-933: 15,000 agreed on the dear plan for 1 June; June is not asked
    10,000 of the old plan."""
    held = _held(monkeypatch, [LAPSED], DEAR, _at(6), agreed=15000)
    assert held == DEAR
