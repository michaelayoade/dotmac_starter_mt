"""What is said about a month that was paid already: to whoever decides, and to
the person, without an amount; and what a take-back's message says. Written
from the rules; not run."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import differences, pay, payroll_days
from dotmac_payroll.records import Loan
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit import test_payroll_differences as plus
from tests.unit import test_payroll_final_pay as road
from tests.unit import test_payroll_take_back as back

chosen, db, days = road.chosen, road.db, plus.days
_as_an_action = road._as_an_action
on, heard = back.on, back.heard
_JUNE = (date(2030, 6, 1), date(2030, 6, 30))


def _due() -> differences.Due:
    return differences.Due(*_JUNE, {}, Decimal("0.5"), Decimal(1), ())


@pytest.fixture
def paid_june(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """June was paid; what it comes to now is the list's first item."""
    found: list[object] = [_due()]
    # the names payroll_days itself holds
    monkeypatch.setattr(
        payroll_days,
        "paid_months",
        stand_in(payroll_days.paid_months, lambda *a: [_JUNE]),
    )
    monkeypatch.setattr(
        payroll_days,
        "outstanding",
        stand_in(payroll_days.outstanding, lambda *a, **k: found[0]),
    )
    monkeypatch.setattr(
        payroll_days, "_has_left", stand_in(payroll_days._has_left, lambda *a: False)
    )
    monkeypatch.setattr(payroll_days, "resolve", lambda *a, **k: 12)
    monkeypatch.setattr(payroll_days, "company_day", lambda *a: date(2030, 7, 10))
    return found


def _words(decided: bool) -> str:
    return payroll_days.paid_words(None, uuid4(), uuid4(), *_JUNE, decided)


def test_before_a_decision_the_approver_reads_the_month_was_paid(
    paid_june: list[object],
) -> None:
    assert _words(False).startswith("June 2030 was paid already")


@pytest.mark.parametrize(
    ("found", "said"),
    [
        (_due(), "the difference comes with the next pay."),
        (differences.NotFollowed(_JUNE[0], "why"), "payroll looks at the difference."),
        (None, ""),
    ],
)
def test_after_it_the_approver_reads_what_happens(
    paid_june: list[object], found: object, said: str
) -> None:
    paid_june[0] = found
    words = _words(True)
    assert words.endswith(said) and bool(words) == bool(said)


def test_the_person_is_told_without_an_amount(
    paid_june: list[object], monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[dict[str, object]] = []
    monkeypatch.setattr(
        payroll_days,
        "raise_notice",
        stand_in(
            payroll_days.raise_notice,
            lambda db, tenant, code, **said: sent.append({"code": code, **said}),
        ),
    )
    person = uuid4()
    payroll_days.paid_tell(
        None, uuid4(), person, *_JUNE, "cancelled:x", datetime.now(UTC)
    )
    (one,) = sent
    assert one["code"] == payroll_days.DIFFERENCE_NEXT.code
    assert one["values"] == {"month": "June 2030"}
    assert one["audiences"] == {"person": [person]}


def test_every_message_has_a_text_for_every_channel() -> None:
    for notices, texts in (
        (payroll_days._NOTICES, payroll_days._TEXTS),
        ((pay.TAKE_BACK_NOTICE,), pay.TAKE_BACK_TEXTS),
    ):
        for notice in notices:
            assert set(notice.channels) == {"email", "screen"}
            mine = [text for text in texts if text.code == notice.code]
            assert sorted(text.channel for text in mine) == sorted(notice.channels)
            assert all(text.fields <= set(notice.variables) for text in mine)
    for text in payroll_days._TEXTS:
        assert text.fields == {"month"}
    for text in pay.TAKE_BACK_TEXTS:
        assert text.fields == {"month", "quantity", "amount", "instalments"}
        said = text.body.lower()
        assert not any(word in said for word in ("suspen", "leave of", "absen"))


def test_approving_tells_month_days_amount_and_instalments(
    db: Session,
    days: plus._Days,
    on: None,
    heard: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[dict[str, object]] = []
    monkeypatch.setattr(
        pay,
        "raise_notice",
        stand_in(
            pay.raise_notice, lambda db, tenant, code, **said: sent.append(said) or 1
        ),
    )
    tenant, _ = back._june_too_high(db, days)
    back._paid(monkeypatch, 500)
    back._draft(db, tenant)
    loan = db.scalar(select(Loan))
    assert not sent  # nobody is told of what nobody approved
    pay.approve_loan(db, tenant_id=tenant.id, actor=uuid4(), loan_id=loan.id)
    (one,) = sent
    assert one["key"] == f"{pay.TAKE_BACK_NOTICE.code}:{loan.id}"
    # a quarter of 30 counted days
    assert one["values"] == {
        "month": "June 2030",
        "quantity": "7.5 days",
        "amount": "XTS 250.00",
        "instalments": "3",
    }


def test_a_message_never_handed_over_takes_nothing_not_on_a_final_pay_either(
    db: Session,
    days: plus._Days,
    on: None,
    heard: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, person = back._june_too_high(db, days)
    back._paid(monkeypatch, 500)
    back._draft(db, tenant)
    loan = db.scalar(select(Loan))
    pay.approve_loan(db, tenant_id=tenant.id, actor=uuid4(), loan_id=loan.id)
    final = pay.propose_run(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        run_ref="final",
        period_start=date(2030, 7, 1),
        period_end=date(2030, 7, 31),
        currency=road._MONEY,
        only=(person,),
        final_day=date(2030, 7, 31),
    )
    assert road._lines(db, final.run_id).get("loans", 0) == 0
    assert pay.owed(db, loan) == 250


def test_a_dropped_take_back_withdraws_its_message(
    db: Session,
    days: plus._Days,
    on: None,
    heard: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, _ = back._june_too_high(db, days)
    back._paid(monkeypatch, 500)
    back._draft(db, tenant)
    loan = db.scalar(select(Loan))
    asked = pay.TAKE_BACK_NOTICE.still_valid
    key = f"{pay.TAKE_BACK_NOTICE.code}:{loan.id}"
    assert asked(db, tenant.id, key, datetime.now(UTC)) is None
    pay.drop_loan(db, tenant_id=tenant.id, actor=uuid4(), loan_id=loan.id)
    assert asked(db, tenant.id, key, datetime.now(UTC))
