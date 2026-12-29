"""Hours or days approved after somebody left: said to the office while no
payslip has paid them, and told at the person's private address without an
amount. Written from the rules; not run."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import pay, payroll_days
from dotmac_payroll.ports import DAYS_SOURCES, LEAVERS
from dotmac_payroll.records import Payslip
from dotmac_payroll.settings import DIFFERENCE_MONTHS
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit import test_payroll_differences as plus
from tests.unit import test_payroll_final_pay as road

chosen, db, days = road.chosen, road.db, plus.days
_as_an_action = road._as_an_action


def _leaver(monkeypatch: pytest.MonkeyPatch, person: str, last: date) -> None:
    leavers = SimpleNamespace(left=lambda db, tenant: {person: last})
    monkeypatch.setattr(
        pay,
        "active_contributions",
        lambda point: (
            (leavers,)
            if point == LEAVERS
            else (object(),)
            if point == DAYS_SOURCES
            else ()
        ),
    )
    monkeypatch.setattr(pay, "company_day", lambda *a: date(2030, 7, 15))


def test_owed_until_a_posted_payslip_pays_it(
    db: Session, days, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, person = plus._june_paid_half(db)
    _leaver(monkeypatch, person, date(2030, 6, 30))
    assert pay.owed_after_leaving(db, tenant.id) == []
    plus._given_back(days)
    (one,) = pay.owed_after_leaving(db, tenant.id)
    assert (one.period_start, one.amount, one.by_run) == (date(2030, 6, 1), 500, True)
    plus._posted(db, plus._month(db, tenant, person, 7, "july"))
    assert pay.owed_after_leaving(db, tenant.id) == []


def test_nobody_who_has_not_left(
    db: Session, days, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, person = plus._june_paid_half(db)
    plus._given_back(days)
    _leaver(monkeypatch, person, date(2030, 7, 31))
    assert pay.owed_after_leaving(db, tenant.id) == []


def _owed(person) -> pay.OwedLeaver:
    return pay.OwedLeaver(
        str(person),
        date(2030, 6, 30),
        date(2030, 6, 1),
        uuid4(),
        "XTS",
        Decimal(500),
        Decimal(1),
        True,
    )


@pytest.mark.parametrize("address", ["", "own@example.org"])
def test_told_once_at_the_private_address_and_without_an_amount(
    address: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    person, sent = uuid4(), []
    one = _owed(person)
    monkeypatch.setattr(
        payroll_days.pay,
        "owed_after_leaving",
        stand_in(payroll_days.pay.owed_after_leaving, lambda *a, **k: [one, one]),
    )
    monkeypatch.setattr(payroll_days, "private_address_of", lambda *a: address)
    monkeypatch.setattr(
        payroll_days,
        "create_dispatch",
        stand_in(
            payroll_days.create_dispatch, lambda db, tenant, **said: sent.append(said)
        ),
    )
    payroll_days.tell_owed(None, uuid4(), datetime.now(UTC))
    if not address:
        assert sent == []
        return
    assert {said["idempotency_key"] for said in sent} == {sent[0]["idempotency_key"]}
    assert sent[0]["address"] == address
    assert sent[0]["on_conflict"] == "return_existing"
    assert "500" not in sent[0]["text"] + sent[0]["subject"]
    assert "June 2030" in sent[0]["text"]


def test_paid_by_hand_ends_a_line_no_run_pays(
    db: Session, days, chosen, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, person = plus._june_paid_half(db)
    _leaver(monkeypatch, person, date(2030, 6, 30))
    plus._given_back(days)
    slip = db.scalar(select(Payslip))
    say = {"tenant_id": tenant.id, "actor": uuid4(), "payslip_id": slip.id}
    # a month a run still pays is not noted as paid by hand
    with pytest.raises(pay.Refused, match="no pay run"):
        pay.note_paid_by_hand(db, **say, reference="made up")
    chosen[DIFFERENCE_MONTHS.key] = 0
    (one,) = pay.owed_after_leaving(db, tenant.id)
    assert not one.by_run
    pay.note_paid_by_hand(db, **say, reference="made up")
    assert pay.owed_after_leaving(db, tenant.id) == []
    with pytest.raises(pay.Refused):
        pay.note_paid_by_hand(db, **say, reference="again")
    # and no later run pays it again, however far back one then looks
    chosen[DIFFERENCE_MONTHS.key] = 6
    july = plus._month(db, tenant, person, 7, "july")
    assert road._lines(db, july.run_id)["basic"] == 1000


def test_a_note_is_taken_back_and_holds_its_payslip_while_it_stands(
    db: Session, days, chosen, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, person = plus._june_paid_half(db)
    _leaver(monkeypatch, person, date(2030, 6, 30))
    plus._given_back(days)
    chosen[DIFFERENCE_MONTHS.key] = 0
    slip = db.scalar(select(Payslip))
    say = {"tenant_id": tenant.id, "actor": uuid4(), "payslip_id": slip.id}
    with pytest.raises(pay.Refused, match="No payment by hand"):
        pay.take_back_paid_by_hand(db, **say, reason="made up")
    pay.note_paid_by_hand(db, **say, reference="made up")
    # a payslip made again would pay what was paid by hand a second time
    with pytest.raises(pay.Refused, match="mark what they received"):
        pay.reverse_payslip(db, **say, reason="made up")
    pay.take_back_paid_by_hand(db, **say, reason="made up")
    (one,) = pay.owed_after_leaving(db, tenant.id)
    assert one.payslip_id == slip.id
    pay.note_paid_by_hand(db, **say, reference="again")
    assert pay.owed_after_leaving(db, tenant.id) == []
