"""Super administrators whose sign-in is off: the leavers' road ends sign-in
and sessions but never takes that role. Another Super administrator takes their
roles away here, and finds it under "What waits for me"."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import waiting
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    ActionSpec,
    ListContext,
    ListSpec,
    VersionSpec,
)
from dotmac_kernel.models import Party, PartyRoleGrant, Role
from dotmac_kernel.permissions import SUPER_ROLE
from dotmac_kernel.role_rights import (
    RoleRightsRefusal,
    is_super_administrator,
    take_staff,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from sqlalchemy import exists, func, select

LIST: Final = "access_admin.left_super"
ROUTE: Final = "left_super"
PATH: Final = "/left-super-administrators"
READ: Final = "access_admin.users.read"
MANAGE: Final = "access_admin.grants.manage"


def _uuid(raw: object) -> UUID | None:
    try:
        return UUID(str(raw))
    except ValueError:
        return None


def _statement(tenant_id: UUID) -> Any:
    holds = exists().where(
        PartyRoleGrant.tenant_id == tenant_id,
        PartyRoleGrant.party_id == Party.id,
        Role.tenant_id == tenant_id,
        Role.id == PartyRoleGrant.role_id,
        Role.slug == SUPER_ROLE,
    )
    return select(Party.id, Party.display_name).where(
        Party.tenant_id == tenant_id, Party.is_active.is_(False), holds
    )


class LeftSuperReader:
    def _window(
        self,
        ctx: ListContext,
        offset: int,
        limit: int,
        ids: Any = None,
        descending: bool = False,
    ) -> list[dict[str, Any]]:
        statement = _statement(ctx.tenant_id)
        if ids is not None:
            statement = statement.where(Party.id.in_(ids))
        name = Party.display_name.desc() if descending else Party.display_name
        statement = statement.order_by(name, Party.id)
        return [
            {"id": str(row.id), "person": row.display_name}
            for row in ctx.db.execute(statement.offset(offset).limit(limit))
        ]

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._window(
            ctx,
            query.offset,
            query.per_page,
            descending=query.sort_dir == "desc",
        )

    def count(self, ctx: ListContext, query: Any) -> int:
        held = _statement(ctx.tenant_id).subquery()
        return ctx.db.scalar(select(func.count()).select_from(held)) or 0

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        return self._window(ctx, 0, limit)

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [row["id"] for row in self._window(ctx, 0, limit)]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> Mapping[str, Mapping[str, Any]]:
        wanted = [found for found in map(_uuid, ids) if found is not None]
        return {row["id"]: row for row in self._window(ctx, 0, len(wanted), wanted)}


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
    return "left" if LeftSuperReader().records(ctx, [record_id]) else "other"


_REFUSED = T("access_admin.refused.take_left", "Their roles cannot be taken away")


def _take(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    party_id = _uuid(record_id)
    if party_id is None or not LeftSuperReader().records(ctx, [record_id]):
        raise ActionRefused(_REFUSED)
    try:
        take_staff(
            ctx.db,
            tenant_id=ctx.tenant_id,
            party_id=party_id,
            why=values.get("reason", ""),
            actor_party_id=UUID(ctx.actor_id),
        )
    except RoleRightsRefusal as exc:
        raise ActionRefused(_REFUSED) from exc


def waits(ctx: ListContext) -> waiting.WaitingKind | None:
    """Only a Super administrator can do it, so only theirs waits."""
    if not is_super_administrator(ctx.db, ctx.tenant_id, UUID(ctx.actor_id)):
        return None
    count = LeftSuperReader().count(ctx, None)
    if not count:
        return None
    return waiting.WaitingKind(
        code=LIST,
        label="Super administrators whose sign-in is off",
        list_code=LIST,
        filters={},
        count=min(count, waiting.LIMIT),
        more=count > waiting.LIMIT,
        oldest=None,
    )


waiting.install_waiting_source(LIST, waits)

CATALOGUE = ColumnCatalogueSpec(
    LIST,
    (
        ColumnSpec(
            "person",
            T("access_admin.col.person", "Person"),
            True,
            sortable=True,
            priority=1,
        ),
    ),
    default_sort="person",
    page_size=50,
    page_sizes=(25, 50, 100),
)

LIST_SPEC = ListSpec(
    code=LIST,
    title=T(
        "access_admin.list.left_super", "Super administrators whose sign-in is off"
    ),
    route=ROUTE,
    read=READ,
    columns=LIST,
    reader=LeftSuperReader(),
    version=VersionSpec(of=lambda row: "left", read=_read),
    actions=(
        ActionSpec(
            "take_roles",
            T("access_admin.action.take_roles", "Take the roles away"),
            MANAGE,
            _take,
            confirm=T(
                "access_admin.action.take_roles.effect",
                "Super administrator and every staff role end.",
            ),
            fields=(
                ActionField(
                    "reason",
                    T("access_admin.field.reason", "Reason"),
                    "textarea",
                    max_length=400,
                ),
            ),
            refusals=(_REFUSED,),
        ),
    ),
)

__all__ = ["CATALOGUE", "LIST", "LIST_SPEC", "PATH", "READ", "ROUTE", "waits"]
