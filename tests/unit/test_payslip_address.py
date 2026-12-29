"""Where a payslip may go, and that a change waits for the person."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from dotmac_kernel.access_links import HeldAddress, LinkError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import payslip_mail
from dotmac_payroll.payslip_mail import answered_only, choose
from dotmac_people import link_tries, payslip_address
from dotmac_people.records import EmploymentPeriod, Ending
from sqlalchemy.orm import Session

_THEN = datetime(2030, 1, 1, tzinfo=UTC)
_LATER = _THEN + timedelta(days=1)


def test_nothing_goes_without_a_confirmed_or_recorded_address() -> None:
    assert choose("", None, "", [], []).to == ""


def test_an_address_the_employer_records_later_waits_for_the_person() -> None:
    choice = choose("old@example.test", _THEN, "", [("new@example.test", _LATER)], [])
    assert (choice.to, choice.pending, choice.tell) == (
        "",
        "new@example.test",
        "old@example.test",
    )


def test_once_the_person_confirms_it_takes_over() -> None:
    choice = choose(
        "old@example.test",
        _THEN,
        "new@example.test",
        [("old@example.test", _THEN)],
        ["new@example.test"],
    )
    assert (choice.to, choice.stored, choice.pending) == (
        "new@example.test",
        "new@example.test",
        "",
    )


def test_an_address_taken_away_gives_way_only_to_the_persons_own() -> None:
    assert choose("old@example.test", _THEN, "", [], []).to == ""
    assert choose("old@example.test", _THEN, "", [], ["me@example.test"]).to == (
        "me@example.test"
    )


def test_without_a_sign_in_only_an_answered_recorded_address() -> None:
    recorded = [("new@example.test", _LATER), ("old@example.test", _THEN)]
    assert answered_only("", recorded) == ""
    assert answered_only("old@example.test", recorded) == ""
    assert answered_only("new@example.test", recorded) == "new@example.test"
    assert answered_only("new@example.test", []) == ""


def test_with_a_sign_in_the_first_recorded_address_waits_too() -> None:
    choice = choose("", None, "", [("new@example.test", _THEN)], [])
    assert (choice.to, choice.stored, choice.pending) == ("", "", "new@example.test")
    confirmed = choose("", None, "new@example.test", [], ["new@example.test"])
    assert confirmed.to == "new@example.test"


@pytest.mark.parametrize("by_person", [False, True])
def test_an_ended_link_is_made_again_only_by_a_person(
    monkeypatch: pytest.MonkeyPatch, by_person: bool
) -> None:
    made: list[int] = []
    held = HeldAddress("a@example.test", _THEN)
    ended = SimpleNamespace(ended_at=_THEN, ends_at=_LATER, created_at=_THEN)
    monkeypatch.setattr(
        payslip_mail, "_held", stand_in(payslip_mail._held, lambda *a: held)
    )
    monkeypatch.setattr(
        payslip_mail,
        "_base",
        stand_in(payslip_mail._base, lambda *a: "https://example.test"),
    )
    monkeypatch.setattr(
        payslip_mail,
        "links_of",
        stand_in(payslip_mail.links_of, lambda db, **k: [ended]),
    )
    monkeypatch.setattr(
        payslip_mail,
        "end_links",
        stand_in(payslip_mail.end_links, lambda db, **k: None),
    )

    def make_link(db, **k):
        made.append(1)
        raise payslip_mail.LinkError("stop here")

    monkeypatch.setattr(payslip_mail, "make_link", make_link)
    employee = SimpleNamespace(employee_id=uuid4())
    payslip_mail._ask_to_confirm(
        None, uuid4(), employee, uuid4(), _LATER, by_person=by_person
    )
    assert made == ([1] if by_person else [])


def test_the_company_cannot_switch_the_second_fact_off() -> None:
    assert payslip_mail._PURPOSE.fact_always
    assert not any(s.key.endswith("_fact") for s in payslip_mail._PURPOSE.settings())


def test_wrong_tries_over_all_links_shut_it_until_opened(monkeypatch) -> None:
    links = [SimpleNamespace(wrong_total=6), SimpleNamespace(wrong_total=4)]
    monkeypatch.setattr(
        link_tries, "links_of", stand_in(link_tries.links_of, lambda db, **k: links)
    )
    monkeypatch.setattr(link_tries, "resolve", lambda *a, **k: 10)
    person = SimpleNamespace(id=uuid4(), tenant_id=uuid4(), payslip_link_forgiven=0)
    assert link_tries.shut(None, person.tenant_id, person)
    person.payslip_link_forgiven = 10
    assert not link_tries.shut(None, person.tenant_id, person)


def test_a_shut_person_has_no_right_answer(monkeypatch) -> None:
    shut = SimpleNamespace(link_shut=True)
    monkeypatch.setattr(payslip_mail, "payslip_address", _reading(shut))
    assert payslip_mail._last_four(None, uuid4(), uuid4()) is None


def test_a_second_fact_that_is_the_proof_has_to_be_one() -> None:
    with pytest.raises(LinkError):
        replace(payslip_mail._PURPOSE, fact_of=None)


def test_a_shut_link_is_told_once_until_it_is_opened_again(monkeypatch) -> None:
    person = SimpleNamespace(
        employee_id=uuid4(),
        person=uuid4(),
        name="Ada Obi",
        forgiven=0,
        over=False,
        link_shut=True,
    )
    approver = uuid4()
    told: list[dict] = []
    answers = iter([[person.employee_id], [approver, person.person]])
    db = SimpleNamespace()
    db.scalars = lambda query: _Rows(next(answers))
    monkeypatch.setattr(payslip_mail, "payslip_address", _reading(person))
    monkeypatch.setattr(
        payslip_mail,
        "current_staff",
        stand_in(payslip_mail.current_staff, lambda *a, **k: sa.select(sa.literal(1))),
    )
    monkeypatch.setattr(
        payslip_mail,
        "raise_notice",
        stand_in(payslip_mail.raise_notice, lambda *a, **k: told.append(k)),
    )
    payslip_mail.tell_shut(db, uuid4(), datetime(2026, 3, 1, tzinfo=UTC))
    assert told[0]["key"].endswith(f"{person.employee_id}:0")
    assert told[0]["audiences"] == {"pay_approvers": [approver]}


class _Rows(list):
    def all(self) -> list:
        return list(self)


def _reading(shape: object) -> SimpleNamespace:
    return SimpleNamespace(read=lambda *a, **k: shape)


_BOX = "box@example.test"


def _on_record(
    monkeypatch: pytest.MonkeyPatch,
    *,
    passed_on: bool,
    confirmed: datetime = _THEN,
) -> None:
    """One person, the work mailbox recorded and confirmed by them."""
    stubs = {
        "addresses_by_employer": lambda *a, **k: [(_BOX, _THEN)],
        "confirmed_addresses": lambda *a, **k: [(_BOX, confirmed)],
        "held_by_another_since": lambda *a: passed_on,
        "company_day": lambda db, tenant_id, at: at.date(),
        "_ours": lambda *a: True,
    }
    for name, answer in stubs.items():
        monkeypatch.setattr(
            payslip_mail, name, stand_in(getattr(payslip_mail, name), answer)
        )


def _staff(**more: object) -> SimpleNamespace:
    said = {
        "person": uuid4(),
        "address": _BOX,
        "since": _THEN,
        "waiting": "",
        "answered": _BOX,
        "over": False,
        "returned": False,
        "joined": _LATER.date(),
    }
    return SimpleNamespace(**{**said, **more})


_HERE = SimpleNamespace(get=lambda *a, **k: SimpleNamespace(is_active=True))


@pytest.mark.parametrize("signs_in", [True, False], ids=["sign-in", "none"])
def test_a_mailbox_passed_on_gets_no_payslip_of_the_earlier_holder(
    monkeypatch: pytest.MonkeyPatch, signs_in: bool
) -> None:
    def to() -> str:
        if signs_in:
            return payslip_mail._choice(_HERE, uuid4(), _staff()).to
        return payslip_mail._by_hand(_HERE, uuid4(), _staff())

    _on_record(monkeypatch, passed_on=False)
    assert to() == _BOX
    _on_record(monkeypatch, passed_on=True)
    assert to() == ""


def test_after_a_return_an_old_confirmation_does_not_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D-2015. The employer's address alone waits to be confirmed."""
    back = _staff(address="", since=None, returned=True)
    _on_record(monkeypatch, passed_on=False)

    assert payslip_mail._choice(_HERE, uuid4(), back).to == ""

    _on_record(monkeypatch, passed_on=False, confirmed=_LATER)
    assert payslip_mail._choice(_HERE, uuid4(), back).to == _BOX


@pytest.mark.parametrize(
    ("ended", "returned"), [(date(2029, 12, 1), True), (date(2029, 12, 31), False)]
)
def test_a_return_with_no_day_between_keeps_the_address(
    monkeypatch: pytest.MonkeyPatch, ended: date, returned: bool
) -> None:
    engine = sa.create_engine("sqlite:///:memory:")
    EmploymentPeriod.__table__.create(engine)
    tenant, employee_id = uuid4(), uuid4()
    employee = SimpleNamespace(
        id=employee_id,
        tenant_id=tenant,
        party_id=uuid4(),
        employee_name="Ada Obi",
        date_of_joining=_THEN.date(),
        payslip_address=_BOX,
        payslip_address_since=None,
        payslip_address_new=None,
        payslip_address_answered=None,
        payslip_link_forgiven=0,
        status="active",
    )
    monkeypatch.setattr(link_tries, "shut", stand_in(link_tries.shut, lambda *a: False))
    with Session(engine) as session:
        session.add(
            EmploymentPeriod(
                tenant_id=tenant,
                employee_id=employee_id,
                started_on=date(2020, 1, 1),
                ended_on=ended,
                how=Ending.RESIGNED,
                reason="made up",
                ordered_by=uuid4(),
                closed_at=_THEN,
            )
        )
        session.flush()
        db = SimpleNamespace(get=lambda *a, **k: employee, scalar=session.scalar)
        staff = payslip_address.read(db, tenant, employee_id=employee_id)

    assert staff is not None and staff.returned is returned
