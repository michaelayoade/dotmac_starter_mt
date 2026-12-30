"""D-1517: a take-back of pay while the person can't be reached. Not run.

The loan, its note and what became of its message are stand-ins."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import actions, loan_commands, pay

_PERSON, _MAKER, _APPROVER = uuid4(), uuid4(), uuid4()


def _loan() -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        employee_ref=str(_PERSON),
        made_by=_MAKER,
        status="paid_out",
        over_payslip_id=uuid4(),
        paid_out_on=date(2026, 3, 2),
    )


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A take-back that still owes, its message held back: nothing told."""
    said = SimpleNamespace(
        loan=_loan(),
        state="suppressed",
        accepted=None,
        note=None,
        notes=[],
        messages=True,
        suspended=set(),
    )
    monkeypatch.setattr(pay, "_messages_run", lambda: said.messages)
    monkeypatch.setattr(
        pay.access_holds,
        "suspended",
        stand_in(pay.access_holds.suspended, lambda *a: said.suspended),
    )
    monkeypatch.setattr(pay, "_loan", stand_in(pay._loan, lambda *a: said.loan))
    monkeypatch.setattr(
        pay.differences,
        "take_back_of",
        stand_in(pay.differences.take_back_of, lambda *a: object()),
    )
    monkeypatch.setattr(pay, "owed", stand_in(pay.owed, lambda *a: Decimal("10")))
    monkeypatch.setattr(pay, "resolve", lambda *a, **k: False)
    monkeypatch.setattr(pay, "company_day", lambda *a: date(2026, 3, 9))
    monkeypatch.setattr(pay, "_now", lambda: datetime(2026, 3, 9, tzinfo=UTC))
    monkeypatch.setattr(
        pay, "notice_held_back", stand_in(pay.notice_held_back, lambda *a: False)
    )
    monkeypatch.setattr(
        pay, "notice_state", stand_in(pay.notice_state, lambda *a: said.state)
    )
    monkeypatch.setattr(
        pay,
        "notice_accepted_at",
        stand_in(pay.notice_accepted_at, lambda *a: said.accepted),
    )
    monkeypatch.setattr(
        pay, "told_by_hand_note", stand_in(pay.told_by_hand_note, lambda *a: said.note)
    )
    monkeypatch.setattr(
        pay, "_note", stand_in(pay._note, lambda *a: said.notes.append(a[3]))
    )
    return said


def _tell(actor: object = _APPROVER, day: date = date(2026, 3, 5)) -> None:
    pay.note_told_by_hand(
        None,  # type: ignore[arg-type]
        tenant_id=uuid4(),
        actor=actor,  # type: ignore[arg-type]
        loan_id=uuid4(),
        day=day,
        how="At the gate",
    )


def test_ones_own_take_back_is_refused_with_the_setting_off(held) -> None:
    with pytest.raises(pay.Refused, match="Somebody else"):
        _tell(actor=_PERSON)
    assert not held.notes


@pytest.mark.parametrize(
    ("state", "why"),
    [("", "still on its way"), ("unknown", "No message was made")],
)
def test_it_is_no_quicker_way_round_the_message(held, state: str, why: str) -> None:
    held.state = state
    with pytest.raises(pay.Refused, match=why):
        _tell()
    assert not held.notes


def test_with_no_messages_module_it_is_noted(held) -> None:
    held.messages, held.state = False, ""  # alone, the question answers ""
    assert pay.why_not_told(None, held.loan) == "no messages are sent here"  # type: ignore[arg-type]
    _tell()
    assert held.notes == ["told"]


def test_suspended_at_the_approval_it_is_noted(held) -> None:
    held.state, held.suspended = "unknown", {_PERSON}
    _tell()
    assert held.notes == ["told"]


def test_delivered_but_not_told_it_is_noted(held) -> None:
    held.state = "delivered"  # reported after it was given up here
    _tell()
    assert held.notes == ["told"]


def test_without_days_or_hours_the_message_says_some_hours(
    held, monkeypatch: pytest.MonkeyPatch
) -> None:
    said: list[str] = []
    monkeypatch.setattr(
        pay,
        "raise_notice",
        stand_in(
            pay.raise_notice, lambda *a, **k: said.append(k["values"]["quantity"]) or 1
        ),
    )
    loan = held.loan
    loan.currency_code, loan.months = "NGN", 3
    found = SimpleNamespace(
        part_paid=Decimal(1),
        part_due=Decimal(1),
        days_counted=20,
        hours=Decimal(0),
        period_start=date(2026, 2, 1),
    )
    pay._tell_take_back(None, loan, found)  # type: ignore[arg-type]
    assert said == ["some hours"]


@pytest.mark.parametrize("suspended", [True, False])
def test_just_let_in_again_waits_for_the_daily_round(
    held, monkeypatch: pytest.MonkeyPatch, suspended: bool
) -> None:
    held.suspended = {_PERSON} if suspended else set()
    monkeypatch.setattr(
        pay,
        "notice_held_back",
        stand_in(pay.notice_held_back, lambda *a: "#" not in a[-1]),
    )
    monkeypatch.setattr(
        pay,
        "notice_state",
        stand_in(pay.notice_state, lambda *a: "unknown" if "#" in a[-1] else "failed"),
    )
    if suspended:
        _tell()
        assert held.notes == ["told"]
        return
    with pytest.raises(pay.Refused, match="No message was made"):
        _tell()
    assert not held.notes


@pytest.mark.parametrize("day", [date(2026, 3, 1), date(2026, 3, 10)])
def test_the_day_is_from_the_approval_to_today(held, day: date) -> None:
    with pytest.raises(pay.Refused, match="approval"):
        _tell(day=day)


def test_noted_it_is_due_taken_back_it_is_not(held) -> None:
    _tell()
    assert held.notes == ["told"]
    held.note = object()
    assert pay.told(None, held.loan)  # type: ignore[arg-type]
    held.note = None
    assert not pay.told(None, held.loan)  # type: ignore[arg-type]


@pytest.mark.parametrize(("suspended", "asked"), [(True, 0), (False, 1)])
def test_the_message_still_goes_once_they_are_let_in(
    held, monkeypatch: pytest.MonkeyPatch, suspended: bool, asked: int
) -> None:
    held.note = object()  # somebody's word does not stand for the message
    keys: list[str] = []
    monkeypatch.setattr(
        pay.access_holds,
        "suspended",
        stand_in(
            pay.access_holds.suspended, lambda *a: {_PERSON} if suspended else set()
        ),
    )
    monkeypatch.setattr(
        pay,
        "notice_held_back",
        stand_in(pay.notice_held_back, lambda *a: a[-1].count("#") == 0),
    )
    monkeypatch.setattr(
        pay, "_tell_take_back", lambda db, loan, found, key: keys.append(key) or 1
    )
    db = SimpleNamespace(
        execute=lambda *a: SimpleNamespace(all=lambda: [(held.loan, object())]),
        begin_nested=nullcontext,
    )
    assert pay.tell_take_backs_again(db, uuid4()) == asked  # type: ignore[arg-type]
    # the first key was held back at its sending, so a further one
    assert keys == [f"{pay.TAKE_BACK_NOTICE.code}:{held.loan.id}#2"] * asked


def test_only_who_approves_it_says_so_and_only_a_person() -> None:
    offered = {a.code: a for a in actions.LOAN_ACTIONS}
    for code in ("told_by_hand", "take_back_told"):
        assert offered[code].rights == "payroll.loan.approve"
        assert not offered[code].spec["bulk"]
    for command in (loan_commands.TOLD, loan_commands.TOLD_BACK):
        assert command.person_only
        assert command.permission == "payroll.loan.approve"


def test_the_take_back_message_has_the_private_word() -> None:
    assert pay.TAKE_BACK_NOTICE.own_money
