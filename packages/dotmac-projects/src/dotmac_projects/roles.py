"""A step's role is picked from the roles there are, never typed."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.models import Role
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select

from dotmac_projects.contracts import Doer
from dotmac_projects.models import ProjectTemplateTask

STEP_CHANGE = "projects.template_step.change"


def _roles(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.execute(
        select(Role.slug, Role.name)
        .where(Role.tenant_id == ctx.tenant_id)
        .order_by(Role.name)
    )
    return [(str(slug), str(name)) for slug, name in rows]


def done_by_role(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    step = ctx.db.get(ProjectTemplateTask, UUID(str(record_id)))
    assert step is not None and step.tenant_id == ctx.tenant_id
    step.doer, step.doer_role = Doer.ROLE.value, str(values["role"])
    ctx.db.flush()


STEP_ACTIONS = (
    action(
        "role_does",
        T("projects.action.role_does", "Done by a role"),
        STEP_CHANGE,
        done_by_role,
        ask=(
            ActionField(
                "role",
                T("projects.field.role", "Role"),
                "select",
                options=_roles,
                required=True,
            ),
        ),
    ),
)
