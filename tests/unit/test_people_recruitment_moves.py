"""What moves a status by itself moves it by the step's road: real rows, the
real guard."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.access_links import LinkRefused
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import (
    StatusByAction,
    _steps_by_action,
    set_audit_actor,
)
from dotmac_kernel.models import Base, Party, Tenant
from dotmac_kernel.settings_models import DomainSetting
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_people import recruitment, recruitment_public
from dotmac_people.records import JobApplication, JobOffer, JobOpening
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

_TENANT = uuid4()
_NOW = datetime(2030, 6, 1, tzinfo=UTC)


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_people": None}},
    )
    DomainSetting.__table__.create(engine)  # the company's zone
    models = (Tenant, Party, AuditEvent, JobOpening, JobApplication, JobOffer)
    Base.metadata.create_all(engine, tables=[model.__table__ for model in models])
    with Session(engine) as session:
        set_audit_actor(
            session, actor_type="system", actor_label="test", tenant_id=_TENANT
        )
        yield session


@pytest.fixture(autouse=True)
def _nobody_to_tell(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recruitment, "recruiter_persons", lambda *a: set())


def _standing(db: Session, model: Any, status: str, **given: Any) -> Any:
    """A row already in ``status``, the rest of what must be filled made up."""
    made: dict[Any, Any] = {str: "x", int: 1, bool: True, date: date(2030, 1, 1)}
    given |= {"tenant_id": _TENANT, "status": status}
    for column in model.__table__.columns:
        empty = column.default is None and column.server_default is None
        if column.name not in given and not column.nullable and empty:
            kind = column.type.python_type
            given[column.name] = (
                uuid4() if kind is UUID else _NOW if kind is datetime else made[kind]
            )
    row = model(**given)
    table = [model.__table__]
    with _steps_by_action(table, table):
        db.add(row)
        db.flush()
    return row


def test_a_plain_write_is_still_refused(db: Session) -> None:
    offer = _standing(db, JobOffer, "sent")
    with pytest.raises(StatusByAction):
        offer.status = "expired"
        db.flush()


def test_an_offer_past_its_day_expires(db: Session) -> None:
    offer = _standing(db, JobOffer, "sent", valid_until=date(2030, 5, 1))
    recruitment.expire_offers(db, _TENANT, _NOW)
    assert offer.status == "expired"


def test_an_opening_past_its_day_closes_and_is_seen_for_a_while(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recruitment, "resolve", lambda *a, **k: 30)
    opening = _standing(db, JobOpening, "open", closes_on=date(2030, 5, 1))
    recruitment.close_past(db, _TENANT, _NOW)
    assert opening.status == "closed"
    assert opening.kept_until == date(2030, 5, 31)


def test_the_hire_moves_the_application(db: Session) -> None:
    application = _standing(db, JobApplication, "chosen")
    recruitment.follow(db, application, "hired", "hired", "offer_hired")
    assert application.status == "hired"


@pytest.mark.parametrize(
    ("choice", "stands"), [("accept", "accepted"), ("decline", "declined")]
)
def test_the_link_answers_the_offer_it_showed(
    db: Session, monkeypatch: pytest.MonkeyPatch, choice: str, stands: str
) -> None:
    monkeypatch.setattr(recruitment_public, "resolve", lambda *a, **k: True)
    application = _standing(db, JobApplication, "chosen")
    offer = _standing(db, JobOffer, "sent", application_id=application.id)
    recruitment_public._chosen(
        db, _TENANT, application.id, {"choice": f"{choice}:{offer.id}"}
    )
    assert offer.status == stands


def test_the_link_withdraws(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recruitment_public, "resolve", lambda *a, **k: True)
    application = _standing(db, JobApplication, "chosen")
    offer = _standing(db, JobOffer, "sent", application_id=application.id)
    recruitment_public._chosen(db, _TENANT, application.id, {"choice": "withdraw"})
    assert (application.status, offer.status) == ("withdrawn", "withdrawn")


def test_an_offer_nobody_showed_is_not_answered(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recruitment_public, "resolve", lambda *a, **k: True)
    application = _standing(db, JobApplication, "chosen")
    _standing(db, JobOffer, "sent", application_id=application.id)
    with pytest.raises(LinkRefused):
        recruitment_public._chosen(
            db, _TENANT, application.id, {"choice": f"accept:{uuid4()}"}
        )


def test_the_recruiters_hear_of_an_answer(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[Any] = []
    who = uuid4()
    monkeypatch.setattr(recruitment_public, "resolve", lambda *a, **k: True)
    monkeypatch.setattr(recruitment, "recruiter_persons", lambda *a: {who})
    monkeypatch.setattr(
        recruitment_public,
        "raise_notice",
        stand_in(
            recruitment_public.raise_notice, lambda *a, **k: told.append(k["audiences"])
        ),
    )
    opening = _standing(db, JobOpening, "open")
    application = _standing(db, JobApplication, "chosen", opening_id=opening.id)
    offer = _standing(db, JobOffer, "sent", application_id=application.id)
    recruitment_public._chosen(
        db, _TENANT, application.id, {"choice": f"accept:{offer.id}"}
    )
    assert told == [{"person": [who]}]
