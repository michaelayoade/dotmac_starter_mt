"""On the health page: roles an approval process names that nobody holds. What
waits on one waits until somebody chooses who approves; it is never approved or
skipped by itself."""

from __future__ import annotations

from dotmac_kernel.app_health import (
    NOT_WORKING,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
)
from dotmac_kernel.models import Role
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_approvals.grants import KernelPeople
from dotmac_approvals.models import ProcessRun, ProcessRunStep
from dotmac_approvals.process_contracts import RunState, StepState, WhoKind
from dotmac_approvals.processes import get_definition, get_settings
from dotmac_approvals.registry import registered_processes


def _waits(context: HealthContext, code: str) -> bool:
    """Switching off holds for what starts afterwards: an open run still waits."""
    return (
        context.db.scalar(
            select(ProcessRun.id)
            .where(
                ProcessRun.tenant_id == context.tenant_id,
                ProcessRun.process_code == code,
                ProcessRun.state == RunState.OPEN,
            )
            .limit(1)
        )
        is not None
    )


def _waiting_roles(context: HealthContext) -> set[str]:
    """What already waits asks the roles of the version it was started under,
    which its own steps keep (D-1027)."""
    found = context.db.scalars(
        select(ProcessRunStep.assignees)
        .join(ProcessRun, ProcessRun.id == ProcessRunStep.run_id)
        .where(
            ProcessRunStep.tenant_id == context.tenant_id,
            ProcessRun.tenant_id == context.tenant_id,
            ProcessRun.state == RunState.OPEN,
            ProcessRunStep.state.in_((StepState.WAITING, StepState.OPEN)),
        )
    )
    return {
        entry["ref"]
        for assignees in found
        for entry in assignees
        if entry["kind"] == WhoKind.ROLE
    }


def _empty_roles(context: HealthContext) -> list[HealthLine]:
    if context.tenant_id is None:
        return []
    named = _waiting_roles(context)
    for process in registered_processes().values():
        on = get_settings(
            context.db,
            tenant_id=context.tenant_id,
            declaration=process.declaration,
        )
        if not on.approval_required and not _waits(context, process.declaration.code):
            continue  # switched off and nothing started before it still waits
        _, definition = get_definition(
            context.db,
            tenant_id=context.tenant_id,
            declaration=process.declaration,
        )
        named.update(
            who.ref
            for steps, _ in definition.routes
            for step in steps
            for who in step.who
            if who.kind is WhoKind.ROLE
        )
    people = KernelPeople(context.db, context.tenant_id)
    empty = sorted(role for role in named if not people.role_members(role))
    if not empty:
        return [HealthLine("Roles that approve and nobody holds", "0", WORKING)]
    names = dict(
        context.db.execute(
            select(Role.slug, Role.name).where(
                Role.tenant_id == context.tenant_id, Role.slug.in_(empty)
            )
        ).all()
    )
    return [
        HealthLine(
            "Roles that approve and nobody holds",
            f"{len(empty)}: {', '.join(str(names.get(r) or r) for r in empty)}",
            NOT_WORKING,
        )
    ]


APPROVER_ROLES = HealthSection(
    code="approvals.approver_roles",
    title=LocalizedText("approvals.health.roles", "Who approves"),
    read=_empty_roles,
    alarm="workday",
)

__all__ = ["APPROVER_ROLES"]
