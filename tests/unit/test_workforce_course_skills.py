"""A finished course offers a skill; it counts once confirmed, and taking the
course back takes only what that gave. Not run."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import set_audit_actor
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_workforce import skill_offers
from dotmac_workforce.models import SkillOffer, WorkerSkill, WorkforceSkill
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

_TENANT = uuid4()


@pytest.fixture(autouse=True)
def told(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    keys: list[str] = []
    monkeypatch.setattr(
        skill_offers,
        "active_with",
        stand_in(skill_offers.active_with, lambda *a: {uuid4()}),
    )
    monkeypatch.setattr(
        skill_offers,
        "raise_notice",
        stand_in(skill_offers.raise_notice, lambda *a, **m: keys.append(m["key"])),
    )
    return keys


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_workforce": None}},
    )
    models = (Tenant, AuditEvent, WorkforceSkill, WorkerSkill, SkillOffer)
    Base.metadata.create_all(engine, tables=[model.__table__ for model in models])
    with Session(engine) as session:
        set_audit_actor(
            session, actor_type="system", actor_label="test", tenant_id=_TENANT
        )
        yield session


def _skill(db: Session) -> UUID:
    row = WorkforceSkill(tenant_id=_TENANT, code="splicing", name="Splicing")
    db.add(row)
    db.flush()
    return row.id


def _ctx(db: Session) -> SimpleNamespace:
    return SimpleNamespace(db=db, tenant_id=_TENANT, now=datetime.now(UTC))


def _earned(db: Session, skill: UUID, person: UUID, proof: UUID) -> SkillOffer:
    for _ in range(2):  # said twice is offered once
        skill_offers.earned(
            db, _TENANT, person, skill, proof, "Splicing 1", date(2030, 1, 1)
        )
    return db.scalars(select(SkillOffer)).one()


def test_confirmed_it_is_held_and_the_course_taken_back_ends_it(db: Session) -> None:
    skill, person, proof = _skill(db), uuid4(), uuid4()
    offer = _earned(db, skill, person, proof)
    skill_offers.confirm(_ctx(db), str(offer.id), {"proficiency": 3})
    held = db.scalars(select(WorkerSkill)).one()
    assert (held.worker_reference, held.proficiency) == (str(person), 3)
    skill_offers.withdrawn(db, _TENANT, proof)
    assert held.ended_on is not None and offer.status == "withdrawn"


def test_a_skill_held_already_is_left_alone(db: Session) -> None:
    skill, person, proof = _skill(db), uuid4(), uuid4()
    held = WorkerSkill(
        tenant_id=_TENANT,
        worker_reference=str(person),
        skill_id=skill,
        proficiency=5,
        verified_at=datetime(2029, 1, 1, tzinfo=UTC),
    )
    db.add(held)
    db.flush()
    offer = _earned(db, skill, person, proof)
    skill_offers.confirm(_ctx(db), str(offer.id), {"proficiency": 1})
    skill_offers.withdrawn(db, _TENANT, proof)
    assert (held.proficiency, held.ended_on) == (5, None)


def test_decided_once(db: Session) -> None:
    offer = _earned(db, _skill(db), uuid4(), uuid4())
    skill_offers.decline(_ctx(db), str(offer.id), {})
    with pytest.raises(ConflictError):
        skill_offers.confirm(_ctx(db), str(offer.id), {"proficiency": 3})


def test_the_skill_stays_while_another_course_stands(db: Session) -> None:
    skill, person = _skill(db), uuid4()
    first, second = uuid4(), uuid4()
    for proof in (first, second):
        skill_offers.earned(
            db, _TENANT, person, skill, proof, "Splicing", date(2030, 1, 1)
        )
        offer = db.scalars(select(SkillOffer).where(SkillOffer.proof == proof)).one()
        skill_offers.confirm(_ctx(db), str(offer.id), {"proficiency": 3})
    held = db.scalars(select(WorkerSkill)).one()
    skill_offers.withdrawn(db, _TENANT, first)
    assert held.ended_on is None
    skill_offers.withdrawn(db, _TENANT, second)
    assert held.ended_on is not None


def test_told_under_one_key_a_day(db: Session, told: list[str]) -> None:
    skill = _skill(db)
    for _ in range(2):
        skill_offers.earned(
            db, _TENANT, uuid4(), skill, uuid4(), "Splicing", date(2030, 1, 1)
        )
    assert len(set(told)) == 1
