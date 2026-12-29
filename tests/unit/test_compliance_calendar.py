"""What must hold for the duty calendar: every period is there, it stays open
until somebody gives proof, and a rule changes only what has not begun."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest
from dotmac_compliance_reporting import calendar, holders
from dotmac_compliance_reporting.models import (
    TENANT_MODELS,
    DutyPeriod,
    ReportingObligation,
)
from dotmac_compliance_reporting.proofs import ProofSource
from dotmac_compliance_reporting.service import ComplianceRefused, create_obligation
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.models import CompanyCalendar, CompanyDayOff, Tenant
from dotmac_kernel.settings_models import DomainSetting
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT, ME = uuid.uuid4(), uuid.uuid4()
NOW = datetime(2026, 4, 2, 9, 0, tzinfo=UTC)
TODAY = NOW.date()


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_compliance": None}},
    )
    kernel = (Tenant, AuditEvent, DomainSetting, CompanyCalendar, CompanyDayOff)
    for model in (*kernel, *TENANT_MODELS):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="alpha", name="Alpha"))
        session.flush()
        yield session
    engine.dispose()


def _duty(db: Session, *, rhythm: str = "monthly", starts: date = date(2026, 1, 1)):
    duty = create_obligation(
        db, tenant_id=TENANT, code="A", jurisdiction="Office", title="Return"
    )
    calendar.set_calendar(
        db,
        tenant_id=TENANT,
        actor_id=ME,
        duty_id=duty.id,
        rhythm=rhythm,
        starts_on=starts,
        responsible_party_id=ME,
    )
    _term(db, duty.id, date(2026, 1, 1), 21)
    return duty


def _term(db, duty_id, applies_from: date, day: int, rate: int | None = None):
    calendar.set_term(
        db,
        tenant_id=TENANT,
        actor_id=ME,
        duty_id=duty_id,
        applies_from=applies_from,
        due_day=day,
        months_after=1,
        rate_basis_points=rate,
        today=TODAY,
    )


def _periods(db: Session) -> list[DutyPeriod]:
    return list(db.scalars(select(DutyPeriod).order_by(DutyPeriod.period_start)))


@pytest.mark.parametrize(
    ("day", "months_after", "expected"),
    [
        (21, 1, date(2027, 1, 21)),
        (31, 2, date(2027, 2, 28)),
        (10, 0, date(2026, 12, 10)),
    ],
)
def test_a_due_date_stays_inside_its_month(
    day: int, months_after: int, expected: date
) -> None:
    got = calendar.due_date(
        date(2026, 12, 31), due_day=day, months_after=months_after
    )
    assert got == expected


def test_every_period_is_made_once_and_holes_are_filled(db: Session) -> None:
    _duty(db)
    made = calendar.fill_periods(db, tenant_id=TENANT, today=TODAY)
    assert made == 7  # January to July
    assert calendar.fill_periods(db, tenant_id=TENANT, today=TODAY) == 0
    db.delete(_periods(db)[1])
    db.flush()
    assert calendar.fill_periods(db, tenant_id=TENANT, today=TODAY) == 1


def test_it_stays_until_done_with_proof_and_can_be_reopened(db: Session) -> None:
    _duty(db)
    calendar.fill_periods(db, tenant_id=TENANT, today=TODAY)
    first = _periods(db)[0]
    assert calendar.level(first, today=TODAY, soon_days=14) == "late"
    shown = len(calendar.open_periods(db, tenant_id=TENANT))
    with pytest.raises(ComplianceRefused):
        calendar.mark_done(
            db, tenant_id=TENANT, actor_id=ME, period_id=first.id, proof=" ", now=NOW
        )
    calendar.mark_done(
        db, tenant_id=TENANT, actor_id=ME, period_id=first.id, proof="R-1", now=NOW
    )
    assert (first.closed_by_id, first.proof) == (ME, "R-1")
    assert len(calendar.open_periods(db, tenant_id=TENANT)) == shown - 1
    calendar.reopen(
        db, tenant_id=TENANT, actor_id=ME, period_id=first.id, reason="Wrong slip"
    )
    assert first.status == "open" and first.closed_by_id is None


def test_a_new_rule_leaves_periods_that_began(db: Session) -> None:
    duty = _duty(db)
    calendar.fill_periods(db, tenant_id=TENANT, today=TODAY)
    _term(db, duty.id, date(2026, 1, 2), 14, rate=750)
    by_start = {period.period_start: period for period in _periods(db)}
    assert by_start[date(2026, 4, 1)].due_on == date(2026, 5, 21)
    # the 14th is a Sunday: the working day before
    assert by_start[date(2026, 5, 1)].due_on == date(2026, 6, 12)
    assert by_start[date(2026, 5, 1)].rate_basis_points == 750


def test_a_duty_switched_off_keeps_its_open_periods(db: Session) -> None:
    duty = _duty(db, rhythm="quarterly")
    calendar.fill_periods(db, tenant_id=TENANT, today=TODAY)
    there = len(_periods(db))
    duty.active = False
    db.flush()
    assert calendar.fill_periods(db, tenant_id=TENANT, today=date(2027, 4, 2)) == 0
    assert len(calendar.open_periods(db, tenant_id=TENANT)) == there


def test_an_event_starts_one_period_per_subject(db: Session) -> None:
    duty = create_obligation(
        db, tenant_id=TENANT, code="E", jurisdiction="Office", title="File"
    )
    calendar.set_calendar(
        db,
        tenant_id=TENANT,
        actor_id=ME,
        duty_id=duty.id,
        rhythm="event",
        starts_on=date(2026, 1, 1),
        responsible_party_id=None,
        event_word="invoice_made",
    )
    calendar.set_term(
        db,
        tenant_id=TENANT,
        actor_id=ME,
        duty_id=duty.id,
        applies_from=date(2026, 1, 1),
        rate_basis_points=None,
        today=TODAY,
        event_days=3,
    )
    said = {"tenant_id": TENANT, "word": "invoice_made", "on": TODAY}
    assert calendar.record_event(db, subject="1", **said) == 1
    assert calendar.record_event(db, subject="1", **said) == 0
    assert calendar.record_event(db, subject="2", **said) == 1


def test_a_proof_ticks_and_reopens_but_never_on_cant_tell(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer = ["cant_tell"]
    source = ProofSource("asked", "Asked", lambda *_: answer[0])
    monkeypatch.setattr(calendar, "proofs", lambda: (source,))
    duty = _duty(db)
    duty.proof_code = "asked"
    calendar.fill_periods(db, tenant_id=TENANT, today=TODAY)
    there = len(_periods(db))
    assert calendar.check_proofs(db, tenant_id=TENANT, now=NOW) == 0
    answer[0] = "done"
    assert calendar.check_proofs(db, tenant_id=TENANT, now=NOW) == there
    answer[0] = "cant_tell"
    assert calendar.check_proofs(db, tenant_id=TENANT, now=NOW) == 0
    answer[0] = "not_done"
    assert calendar.check_proofs(db, tenant_id=TENANT, now=NOW) == there
    assert all(period.status == "open" for period in _periods(db))


def test_what_a_person_closed_a_proof_never_reopens(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = ProofSource("asked", "Asked", lambda *_: "not_done")
    monkeypatch.setattr(calendar, "proofs", lambda: (source,))
    duty = _duty(db)
    duty.proof_code = "asked"
    calendar.fill_periods(db, tenant_id=TENANT, today=TODAY)
    first = _periods(db)[0]
    calendar.mark_done(
        db, tenant_id=TENANT, actor_id=ME, period_id=first.id, proof="R-1", now=NOW
    )
    assert calendar.check_proofs(db, tenant_id=TENANT, now=NOW) == 0
    assert first.status == "done"


def test_the_usual_duties_are_offered_off_and_without_a_date(db: Session) -> None:
    assert calendar.suggest(db, tenant_id=TENANT) == len(calendar.SUGGESTED)
    assert calendar.suggest(db, tenant_id=TENANT) == 0
    assert calendar.fill_periods(db, tenant_id=TENANT, today=TODAY) == 0
    duties = db.scalars(select(ReportingObligation)).all()
    assert not any(duty.active or duty.rhythm for duty in duties)


def test_a_duty_of_somebody_gone_goes_to_the_manager_or_nobody(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    boss = uuid.uuid4()
    duty = _duty(db)
    monkeypatch.setattr(holders, "works", lambda _db, _t, person: person == boss)
    monkeypatch.setattr(holders, "manager_of", lambda *_: boss)
    assert holders.holders(db, TENANT, duty) == {boss}
    monkeypatch.setattr(holders, "manager_of", lambda *_: None)
    assert holders.unheld(db, TENANT) == [duty]


def test_a_month_closed_again_starts_no_second_duty(db: Session) -> None:
    duty = create_obligation(
        db, tenant_id=TENANT, code="M", jurisdiction="Office", title="Report"
    )
    calendar.set_calendar(
        db,
        tenant_id=TENANT,
        actor_id=ME,
        duty_id=duty.id,
        rhythm="event",
        starts_on=date(2026, 1, 1),
        responsible_party_id=None,
        event_word="month_closed",
    )
    calendar.set_term(
        db,
        tenant_id=TENANT,
        actor_id=ME,
        duty_id=duty.id,
        applies_from=date(2026, 1, 1),
        rate_basis_points=None,
        today=TODAY,
        event_days=5,
    )
    said = {"tenant_id": TENANT, "word": "month_closed", "subject": "p1", "once": True}
    assert calendar.record_event(db, on=date(2026, 4, 2), **said) == 1
    assert calendar.record_event(db, on=date(2026, 4, 9), **said) == 0
