"""Deciding what is about yourself. One person may do it, with a warning on the
page and a line in the history; a company that wants a second person says so in
one setting, off at the start."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.audit import AuditEvent, write_audit_event
from dotmac_kernel.dataset_query import among, computed
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people.models import Employee
from dotmac_people.records import DisciplineCase
from dotmac_people.settings import SECOND_PERSON_OWN

AUDIT_OWN: Final = "people.decided_own"
AUDIT_OWN_LETTER: Final = "people.case_letter_own"
ABOUT_YOU: Final = "It is about you"


def second_person(db: Session, tenant_id: UUID) -> bool:
    return bool(resolve(db, SECOND_PERSON_OWN, tenant_id=tenant_id))


def note_own(
    db: Session,
    tenant_id: UUID,
    actor: UUID,
    entity: str,
    entity_id: UUID,
    *,
    action: str = AUDIT_OWN,
    why: str = "",
) -> None:
    """In the history: the one person made it or is its subject, and decided."""
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_party_id=actor,
        actor_type="user",
        actor_id=str(actor),
        action=action,
        entity_type=entity,
        entity_id=str(entity_id),
        details={"why": why} if why else {},
    )


BY_THEMSELVES: Final = "by themselves"


def _made_their_own() -> Any:
    """Cases whose letter their own subject made; read from the history."""
    return (
        select(AuditEvent.id)
        .where(
            AuditEvent.tenant_id == DisciplineCase.tenant_id,
            AuditEvent.action == AUDIT_OWN_LETTER,
            AuditEvent.entity_id == sa.cast(DisciplineCase.id, sa.String),
        )
        .exists()
    )


def _own_letter_cases(scope: Any, value: str) -> Any:
    if value != "yes":
        raise ValueError(value)
    return select(DisciplineCase.id).where(
        DisciplineCase.tenant_id == scope.tenant_id, _made_their_own()
    )


#: The tab on the case list: seen by who may read those cases, and no one else.
LETTER_FILTER: Final = among("letter_by", _own_letter_cases)


def _letter_said(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict:
    made = set(
        db.scalars(
            select(DisciplineCase.id).where(
                DisciplineCase.tenant_id == scope.tenant_id,
                DisciplineCase.id.in_(ids),
                _made_their_own(),
            )
        )
    )
    return {i: BY_THEMSELVES if i in made else "" for i in ids}


LETTER_COLUMN: Final = computed("letter_made", "Own letter", _letter_said)


def warning(model: Any, names: str = "employee_id") -> Any:
    """A column of ``model`` for its page, by the field that names whom."""

    def said(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
        about = set(
            db.scalars(
                select(model.id)
                .join(
                    Employee,
                    (Employee.tenant_id == model.tenant_id)
                    & (Employee.id == getattr(model, names)),
                )
                .where(
                    model.tenant_id == scope.tenant_id,
                    model.id.in_(ids),
                    Employee.party_id == viewer.person_id,
                )
            )
        )
        return {i: ABOUT_YOU if i in about else "" for i in ids}

    return computed("your_part", "Your own", said)
