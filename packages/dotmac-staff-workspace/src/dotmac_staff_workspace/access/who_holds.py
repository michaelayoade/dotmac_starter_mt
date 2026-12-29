"""Who holds which right, and through what (a role, an API key, a job): a report
page, for whoever gives roles. Worked out when asked."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import UUID

from dotmac_kernel.access_holds import current as held_now
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import (
    Dataset,
    DatasetPage,
    DatasetQuery,
    SourceColumn,
    SourceFilter,
)
from dotmac_kernel.jobs import active_jobs
from dotmac_kernel.machine_models import MachineCredential
from dotmac_kernel.models import Party, PartyRoleGrant, Role
from dotmac_kernel.page_types import Report, nav_item, page_slot
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.role_rights import codes_of_roles
from dotmac_kernel.web_surfaces import LocalizedText, WebSurfaceContribution
from fastapi import APIRouter
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_staff_workspace.access.roles import hidden_rights

READ = "access_admin.grants.manage"
_CODE = "staff_workspace.who_holds"
_COLUMNS = ("person", "right", "role", "can_sign_in")
_LABELS = {
    "person": "Who",
    "right": "Right",
    "role": "Through",
    "can_sign_in": "Can sign in",
}


def _able(db: Session, tenant_id: UUID, party_id: UUID, active: bool) -> str:
    """Whether they can sign in now, a suspension or leave counted."""
    if not active:
        return "No"
    hold = held_now(db, tenant_id, party_id)
    if hold is None:
        return "Yes"
    if not hold.read_only:
        return "No"
    return "Own records only" if hold.own_only else "Reads only"


def _given(db: Session, scope: TenantScope) -> list[tuple[str, str, str, str]]:
    """``(who, right, through, can sign in)``: by role, by API key, by job."""
    carried: dict[str, list[str]] = {}
    able: dict[UUID, str] = {}
    hidden = hidden_rights()
    shown = active_permissions().codes() - hidden
    grants = db.execute(
        select(Party.id, Party.display_name, Party.is_active, Role.slug)
        .join(
            PartyRoleGrant,
            (PartyRoleGrant.tenant_id == Party.tenant_id)
            & (PartyRoleGrant.party_id == Party.id),
        )
        .join(
            Role,
            (Role.tenant_id == PartyRoleGrant.tenant_id)
            & (Role.id == PartyRoleGrant.role_id),
        )
        .where(Party.tenant_id == scope.tenant_id)
        .order_by(Party.display_name, Party.id, Role.slug)
    ).all()
    out: list[tuple[str, str, str, str]] = []
    for party_id, person, active, role in grants:
        if role not in carried:
            carried[role] = sorted(codes_of_roles(db, scope.tenant_id, (role,)) & shown)
        if party_id not in able:
            able[party_id] = _able(db, scope.tenant_id, party_id, active)
        out += [(person, right, role, able[party_id]) for right in carried[role]]
    keys = db.scalars(
        select(MachineCredential)
        .where(
            MachineCredential.tenant_id == scope.tenant_id,
            MachineCredential.revoked_at.is_(None),
            MachineCredential.is_active.is_(True),
            or_(
                MachineCredential.expires_at.is_(None),
                MachineCredential.expires_at > datetime.now(UTC),
            ),
        )
        .order_by(MachineCredential.label)
    )
    for key in keys:
        out += [
            (key.label, right, "API key", "")
            for right in key.scopes or ()
            if right not in hidden
        ]
    for module, job in active_jobs():
        out += [
            (f"{module}: {job.code}", right, "job", "")
            for right in job.permissions
            if right not in hidden
        ]
    return out


def _rows(
    db: Session, scope: TenantScope, query: DatasetQuery
) -> list[dict[str, object]]:
    wanted = str(query.filters.get("right") or "").strip()
    named = str(query.filters.get("person") or "").strip().casefold()
    out: list[dict[str, object]] = []
    for who, right, through, able in _given(db, scope):
        if (named and named not in who.casefold()) or (wanted and right != wanted):
            continue
        out.append(
            {
                "id": f"{len(out):07d}",
                "person": who,
                "right": right,
                "role": through,
                "can_sign_in": able,
            }
        )
    return out


class _Worked:
    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        return len(_rows(db, scope, query))

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        rows: list[Mapping[str, object]] = list(_rows(db, scope, query))
        if query.after is not None:
            rows = [row for row in rows if str(row["id"]) > query.after]
        shown = rows[: query.limit]
        more = len(rows) > len(shown)
        return DatasetPage(shown, str(shown[-1]["id"]) if more else None)


DATASET = Dataset(
    code=_CODE,
    label="Who holds which right",
    permission=READ,
    key="id",
    order=("id",),
    dated=False,
    reader=_Worked(),
    columns=(
        SourceColumn("id", label="Id"),
        *(SourceColumn(name, label=_LABELS[name]) for name in _COLUMNS),
    ),
    filters=(
        SourceFilter("right", reads=("right",)),
        SourceFilter("person", reads=("person",)),
    ),
    holds_no_money=True,
)
PAGE = Report(
    code="staff_workspace.who_holds_page",
    title=LocalizedText("access_admin.who_holds.title", "Who holds which right"),
    address="/access-rights/who-holds",
    read=READ,
    data=_CODE,
    columns=_COLUMNS,
    filters=("right", "person"),
)

router = APIRouter(tags=["web"])
page_slot(router, PAGE)

SURFACE = WebSurfaceContribution(
    code="who_holds",
    facet="staff_admin",
    routers=(router,),
    pages=(PAGE.web_page,),
    navigation=(nav_item(PAGE, order=23),),
    supported_ui_contract_versions=frozenset({1}),
)
