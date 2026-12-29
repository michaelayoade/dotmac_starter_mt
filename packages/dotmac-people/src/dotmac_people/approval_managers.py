"""Composed beside approvals: a line-manager step asks the staff directory."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from dotmac_approvals import (
    LINE_MANAGER_POINT,
    MANAGE_RUNS_PERMISSION,
    MANAGE_SETTINGS_PERMISSION,
    KernelPeople,
    LineManagerSource,
    Who,
    WhoKind,
    get_definition,
    get_settings,
    hand_step,
    named_steps,
    registered_processes,
    waiting_for,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy.orm import Session

from dotmac_people.empty_posts import tell_hr
from dotmac_people.handover import HANDOVER, NAMED_THERE, HandoverSource
from dotmac_people.leaving import AWAY_WORK, AwayWork
from dotmac_people.queries import line_above
from dotmac_people.service import employee_for_person
from dotmac_people.work import day_of


def _line_above(db: Session, tenant_id: UUID, person_id: UUID) -> tuple[UUID, ...]:
    employee = employee_for_person(db, scope=TenantScope(tenant_id), party_id=person_id)
    if employee is None:
        return ()
    day = day_of(db, tenant_id)
    return tuple(
        one.party_id for one in line_above(db, tenant_id, employee.employee_id, day)
    )


def _passed(db: Session, tenant_id: UUID, person_id: UUID, upto: UUID | None) -> None:
    employee = employee_for_person(db, scope=TenantScope(tenant_id), party_id=person_id)
    if employee is not None:
        tell_hr(db, tenant_id, employee.employee_id, upto)


def _waiting_on(
    db: Session, tenant_id: UUID, person: UUID, first: date, last: date
) -> int:
    """Steps that wait on them now: an approval has no day of its own."""
    declarations = {
        code: process.declaration for code, process in registered_processes().items()
    }
    return len(
        waiting_for(
            db,
            tenant_id=tenant_id,
            person_id=person,
            declarations=declarations,
            people=KernelPeople(db, tenant_id),
        )
    )


def _named_in(db: Session, tenant_id: UUID, person: UUID) -> list[tuple[str, str]]:
    """Processes that name them, in a step of the definition now in force or as
    the approver used when there is no manager: each new request would wait."""
    found = []
    mine = Who(WhoKind.PERSON, str(person))
    for code, process in sorted(registered_processes().items()):
        declaration = process.declaration
        title = declaration.title or code
        settings = get_settings(db, tenant_id=tenant_id, declaration=declaration)
        if settings.fallback_approver == person:
            found.append(
                (f"{code}.fallback", f"{title}: approver when there is no manager")
            )
        _, definition = get_definition(db, tenant_id=tenant_id, declaration=declaration)
        labels = dict.fromkeys(
            step.label
            for steps, _ in definition.routes
            for step in steps
            if mine in step.who
        )
        if labels:
            found.append((f"{code}.steps", f"{title}: {', '.join(labels)}"))
    return found


def _not_from_here(ctx: ListContext, key: str, holder: UUID, to: UUID) -> None:
    """Said here; changing a process stays its own page's."""
    raise ActionRefused(NAMED_THERE)


module = ModuleManifest(
    code="people_managers",
    version="0.1.0",
    dependencies=("people", "approvals"),
    contributions=(
        Contribution(
            AWAY_WORK,
            AwayWork("approval", "Approvals", MANAGE_RUNS_PERMISSION, _waiting_on),
        ),
        Contribution(
            HANDOVER,
            HandoverSource(
                "approval",
                "Approval step",
                MANAGE_RUNS_PERMISSION,
                named_steps,
                hand_step,
            ),
        ),
        Contribution(
            HANDOVER,
            HandoverSource(
                "approval_named",
                "Named in an approval process",
                MANAGE_SETTINGS_PERMISSION,
                _named_in,
                _not_from_here,
            ),
        ),
        Contribution(
            LINE_MANAGER_POINT,
            LineManagerSource(code="people", line_above=_line_above, passed=_passed),
        ),
    ),
)

__all__ = ["module"]
