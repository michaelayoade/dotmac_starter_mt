"""People with a staff sign-in who do not hold Staff, for an administrator to
decide. Nothing gives it to them by itself: a sign-in can be a self-registered
stranger's."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.lists import (
    ActionRefused,
    ActionSpec,
    ListContext,
    ListSpec,
    VersionSpec,
)
from dotmac_kernel.models import (
    Party,
    PartyRoleGrant,
    PartyType,
    PortalAccess,
    Role,
    UserCredential,
)
from dotmac_kernel.permissions import STAFF_ROLE
from dotmac_kernel.role_rights import RoleRightsRefusal, give_staff
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from sqlalchemy import exists, func, or_, select

LIST: Final = "access_admin.without_staff"
ROUTE: Final = "without_staff"
PATH: Final = "/without-staff"
READ: Final = "access_admin.users.read"
MANAGE: Final = "access_admin.grants.manage"


def _uuid(raw: object) -> UUID | None:
    try:
        return UUID(str(raw))
    except ValueError:
        return None


class WithoutStaffReader:
    def _statement(self, ctx: ListContext, query: Any = None) -> Any:
        tid = ctx.tenant_id
        has_staff = exists().where(
            PartyRoleGrant.tenant_id == tid,
            PartyRoleGrant.party_id == Party.id,
            Role.tenant_id == tid,
            Role.id == PartyRoleGrant.role_id,
            Role.slug == STAFF_ROLE,
        )
        signs_in = exists().where(
            UserCredential.tenant_id == tid, UserCredential.party_id == Party.id
        )
        statement = select(Party.id, Party.display_name, Party.email).where(
            Party.tenant_id == tid,
            Party.party_type == PartyType.person,
            Party.is_active.is_(True),
            signs_in,
            ~has_staff,
        )
        needle = (getattr(query, "search", "") or "").strip()
        if needle:
            statement = statement.where(
                or_(
                    Party.display_name.icontains(needle, autoescape=True),
                    Party.email.icontains(needle, autoescape=True),
                )
            )
        return statement

    def _shown(self, ctx: ListContext, statement: Any) -> list[dict[str, Any]]:
        found = ctx.db.execute(statement).all()
        portal = set(
            ctx.db.scalars(
                select(PortalAccess.party_id).where(
                    PortalAccess.tenant_id == ctx.tenant_id,
                    PortalAccess.party_id.in_([row.id for row in found]),
                )
            )
        )
        return [
            {
                "id": str(row.id),
                "person": row.display_name,
                "email": row.email or "",
                "portal": "Yes" if row.id in portal else "",
            }
            for row in found
        ]

    def _window(
        self, ctx: ListContext, query: Any, offset: int, limit: int
    ) -> list[dict[str, Any]]:
        order = Party.display_name.desc() if query.sort_dir == "desc" else None
        return self._shown(
            ctx,
            self._statement(ctx, query)
            .order_by(order if order is not None else Party.display_name, Party.id)
            .offset(offset)
            .limit(limit),
        )

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._window(ctx, query, query.offset, query.per_page)

    def count(self, ctx: ListContext, query: Any) -> int:
        held = self._statement(ctx, query).subquery()
        return ctx.db.scalar(select(func.count()).select_from(held)) or 0

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        return self._window(ctx, query, 0, limit)

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [
            str(row.id)
            for row in ctx.db.execute(
                self._statement(ctx, query).order_by(Party.id).limit(limit)
            )
        ]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> Mapping[str, Mapping[str, Any]]:
        wanted = [found for found in map(_uuid, ids) if found is not None]
        shown = self._shown(ctx, self._statement(ctx).where(Party.id.in_(wanted)))
        return {row["id"]: row for row in shown}


def _read(ctx: ListContext, record_id: str) -> str | None:
    party_id = _uuid(record_id)
    if party_id is None:
        return None
    held = ctx.db.scalar(
        select(Party.id)
        .where(Party.tenant_id == ctx.tenant_id, Party.id == party_id)
        .with_for_update()
    )
    if held is None:
        return None
    return "without" if WithoutStaffReader().records(ctx, [record_id]) else "has"


_REFUSED = T("access_admin.refused.give_staff", "Staff cannot be given to this")


def _give(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    party_id = _uuid(record_id)
    if party_id is None or not WithoutStaffReader().records(ctx, [record_id]):
        raise ActionRefused(_REFUSED)
    try:
        give_staff(
            ctx.db,
            tenant_id=ctx.tenant_id,
            party_id=party_id,
            road="administrator",
            actor_party_id=UUID(ctx.actor_id),
        )
    except RoleRightsRefusal as exc:
        raise ActionRefused(_REFUSED) from exc


def column(key: str, label: str, **how: Any) -> ColumnSpec:
    return ColumnSpec(key, T(f"access_admin.col.{key}", label), True, **how)


CATALOGUE = ColumnCatalogueSpec(
    LIST,
    (
        column("person", "Person", sortable=True, priority=1),
        column("email", "Email", priority=1),
        column("portal", "Has a portal access"),
    ),
    default_sort="person",
    page_size=50,
    page_sizes=(25, 50, 100),
)

LIST_SPEC = ListSpec(
    code=LIST,
    title=T("access_admin.list.without_staff", "Sign-ins without Staff"),
    route=ROUTE,
    read=READ,
    columns=LIST,
    reader=WithoutStaffReader(),
    version=VersionSpec(of=lambda row: "without", read=_read),
    actions=(
        ActionSpec(
            "give_staff",
            T("access_admin.action.give_staff", "Give Staff"),
            MANAGE,
            _give,
            confirm=T(
                "access_admin.action.give_staff.effect",
                "This person becomes staff.",
            ),
            # giving access asks the presser's own code, one person at a time
            confirm_self=True,
            refusals=(_REFUSED,),
        ),
    ),
)

__all__ = ["CATALOGUE", "LIST", "LIST_SPEC", "PATH", "READ", "ROUTE"]
