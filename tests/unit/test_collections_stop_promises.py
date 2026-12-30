"""What a stop keeps to (V2 to V6), over the chasing of one account. Stand-ins
for everything read and written around it. Not run."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_collections import chasing
from dotmac_kernel.testing.stand_ins import stand_in

NOW = datetime(2027, 3, 20, 10, tzinfo=UTC)  # a Saturday is no matter: any day
TODAY = NOW.date()


def _debt(ref: str, **said: object) -> chasing.Debt:
    values: dict[str, object] = {
        "source_owner": "billing",
        "ref": ref,
        "invoice_id": uuid4(),
        "number": ref,
        "account_id": uuid4(),
        "account_label": "made up",
        "subject_ref": "billing-account:x",
        "due_at": datetime(2027, 3, 1, tzinfo=UTC),
        "owed": "XXX 107.50",
        "grace_days": 5,
        "amount": Decimal("107.50"),
        "currency": "XXX",
    }
    return chasing.Debt(**(values | said))  # type: ignore[arg-type]


def _case(**said: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "warned": {"a": "2027-03-10"},
        "waited": {},
        "tries": {},
        "stopped_at": None,
        "stopped_for": [],
        "needs_person": None,
        "arrangement_note": None,
        "handling": chasing.Handling.CHASING,
        "free_since": datetime(2027, 3, 1, tzinfo=UTC),
        "checked_at": NOW - timedelta(minutes=15),
        "subject_ref": "billing-account:x",
        "step": chasing.ReachedStep.WARNING,
        "closed_on": None,
        "oldest_due": date(2027, 3, 1),
    }
    return SimpleNamespace(**(values | said))


def _chase(
    monkeypatch,
    case,
    debts,
    *,
    held=False,
    slip=False,
    paying=False,
    unsent=(),
    now=NOW,
) -> None:
    """One run. ``unsent``: warned days whose message never left."""
    case.checked_at = now - timedelta(minutes=15)  # the runs before it were made
    plan = chasing.Plan(True, (), False, (), None, True, False, False, 2, 3)
    calendar = SimpleNamespace(is_working=lambda day: True)
    handed = datetime(2027, 3, 10, tzinfo=UTC)
    for name, answer in {
        "plan_of": lambda *a: plan,
        "company_day": lambda db, t, when: when.date(),
        "calendar_for": lambda *a: calendar,
        "debts_of": lambda *a: tuple(debts),
        "open_case": lambda *a: case,
        "arrangement_cover": lambda *a: chasing.Cover(frozenset(), frozenset()),
        "_disputed": lambda *a: set(),
        "_held_by_others": lambda *a: held,
        "_never_by_itself": lambda *a: False,
        "_line": lambda db, t, p, c, cs, debt, day: chasing.Line(debt, None),
        "notice_state": lambda db, t, code, key: (
            "" if any(day in key for day in unsent) else "accepted"
        ),
        "notice_accepted_at": lambda *a: handed,
        "slip_waits": lambda *a: slip,
        "under_way": lambda *a: paying,
        "_tell_stop": lambda *a: 1,
    }.items():
        monkeypatch.setattr(chasing, name, answer)
    monkeypatch.setattr(
        chasing.service,
        "_recompute_subject",
        stand_in(chasing.service._recompute_subject, lambda *a, **k: None),
    )
    db = SimpleNamespace(flush=lambda: None)
    chasing.chase_account(db, uuid4(), uuid4(), now, 3, [])


def test_a_second_invoice_whose_warning_never_left_keeps_nobody_off(monkeypatch):
    a, b = _debt("a"), _debt("b")
    case = _case(warned={"a": "2027-03-10", "b": "2027-03-09"})
    _chase(monkeypatch, case, [a, b], unsent=("2027-03-09",))
    assert case.stopped_at and case.stopped_for == ["a"]
    _chase(monkeypatch, case, [b], unsent=("2027-03-09",))  # a is paid
    assert case.stopped_at is None and case.stopped_for == []


def test_what_is_ripe_while_stopped_keeps_the_service_off(monkeypatch):
    a, b = _debt("a"), _debt("b")
    case = _case(stopped_at=NOW - timedelta(days=1), stopped_for=["a"])
    case.warned = {"a": "2027-03-10", "b": "2027-03-09"}
    _chase(monkeypatch, case, [a, b])
    assert case.stopped_for == ["a", "b"]
    _chase(monkeypatch, case, [b])  # a is paid: b keeps it off
    assert case.stopped_at and case.stopped_for == ["b"]


def test_money_on_its_way_for_the_second_does_not_keep_it_off(monkeypatch):
    b = _debt("b")
    case = _case(stopped_at=NOW - timedelta(days=1), stopped_for=["a"])
    case.warned = {"b": "2027-03-09"}
    _chase(monkeypatch, case, [b], slip=True)  # a is paid, b's slip waits
    assert case.stopped_at is None and case.stopped_for == []


def test_a_payment_under_way_for_the_second_does_not_keep_it_off(monkeypatch):
    b = _debt("b")
    case = _case(stopped_at=NOW - timedelta(days=1), stopped_for=["a"])
    case.warned = {"b": "2027-03-09"}
    _chase(monkeypatch, case, [b], paying=True)  # a is paid, b is being paid
    assert case.stopped_at is None and case.stopped_for == []


def test_a_changed_setting_never_stops_before_the_day_named(monkeypatch):
    case = _case(tries={"a": {"named": "2027-03-25"}})
    _chase(monkeypatch, case, [_debt("a")])
    assert case.stopped_at is None
    _chase(monkeypatch, case, [_debt("a")], now=NOW + timedelta(days=5))
    assert case.stopped_at


def test_a_hold_lets_the_stop_and_its_warnings_go(monkeypatch):
    case = _case(stopped_at=NOW - timedelta(days=30), stopped_for=["a"])
    _chase(monkeypatch, case, [_debt("a")], held=True)
    assert case.stopped_at is None and case.warned == {} == case.waited
    _chase(monkeypatch, case, [_debt("a")])  # the hold is lifted
    assert case.stopped_at is None, "stopped on what was said before the hold"


def test_a_waiting_slip_holds_the_stop_for_the_days_set_and_no_longer(monkeypatch):
    case, debt = _case(), _debt("a")
    for days, listed in ((0, False), (2, False), (3, True)):
        _chase(monkeypatch, case, [debt], slip=True, now=NOW + timedelta(days=days))
        assert case.stopped_at is None
        assert (case.needs_person == chasing.PersonNeeded.SLIP_WAITS) is listed
    _chase(monkeypatch, case, [debt], slip=True, now=NOW + timedelta(days=4))
    assert case.stopped_at


def test_money_that_covers_an_invoice_whole_stops_nothing_for_it(monkeypatch):
    case = _case()
    _chase(monkeypatch, case, [_debt("a", on_account=Decimal("107.50"))])
    assert case.stopped_at is None
    assert case.needs_person == chasing.PersonNeeded.MONEY_ON_ACCOUNT
    short = _case()
    _chase(monkeypatch, short, [_debt("a", on_account=Decimal("107.00"))])
    assert short.stopped_at


def test_the_message_names_the_money_on_the_account():
    lines = [chasing.Line(_debt("a", on_account=Decimal("107.00")), None)]
    assert chasing._money_there(lines) == [
        "On your account: XXX 107.00. Still to pay: XXX 0.50."
    ]
    assert chasing._money_there([chasing.Line(_debt("a"), None)]) == []
