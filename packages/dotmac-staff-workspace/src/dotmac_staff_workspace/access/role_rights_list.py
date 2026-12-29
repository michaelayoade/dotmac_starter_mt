"""Rights of roles: one declared list, drawn by the shared pages.

A row is one right of one role: whether the role has it, and who holds the
role. Giving and taking are the kernel's commands (`dotmac_kernel.role_rights`),
previewed and confirmed by the shared pages. The Super administrator's rows say
"every right" and offer nothing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    ActionSpec,
    FilterSpec,
    ListContext,
    ListSpec,
    VersionSpec,
)
from dotmac_kernel.models import Party, PartyRoleGrant, Role, RoleRight
from dotmac_kernel.permissions import SUPER_ROLE, active_permissions
from dotmac_kernel.role_rights import (
    LastAdministratorRefusal,
    RoleRightsRefusal,
    codes_of_roles,
    give_right,
    take_right,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from sqlalchemy import select

from dotmac_staff_workspace.access.roles import hidden_rights

LIST: Final = "access_admin.role_rights"
ROUTE: Final = "role_rights"
PATH: Final = "/role-rights"
READ: Final = "access_admin.roles.read"
MANAGE: Final = "access_admin.roles.manage"
_NAMES_SHOWN: Final = 3

#: What the role has of one right.
_STATES: Final = {
    "given": ("Given", "positive"),
    "included": ("Included in another right", "info"),
    "every": ("Every right", "info"),
    "no": ("Not given", "neutral"),
}


def _area(code: str) -> str:
    owner = active_permissions().owner(code) or "kernel"
    return owner.replace("_", " ").capitalize()


def _rights() -> list[str]:
    catalogue = active_permissions()
    hidden = hidden_rights()
    return sorted(
        code
        for code in catalogue.codes()
        if code not in hidden and not catalogue.require(code).outsiders
    )


def _roles(ctx: ListContext) -> Sequence[Role]:
    return ctx.db.scalars(
        select(Role).where(Role.tenant_id == ctx.tenant_id).order_by(Role.name)
    ).all()


def _holders(ctx: ListContext) -> dict[UUID, list[str]]:
    found: dict[UUID, list[str]] = {}
    for role_id, name in ctx.db.execute(
        select(PartyRoleGrant.role_id, Party.display_name)
        .join(
            Party,
            (Party.tenant_id == PartyRoleGrant.tenant_id)
            & (Party.id == PartyRoleGrant.party_id),
        )
        .where(PartyRoleGrant.tenant_id == ctx.tenant_id, Party.is_active.is_(True))
        .order_by(Party.display_name)
    ):
        found.setdefault(role_id, []).append(name)
    return found


def _names(people: list[str]) -> str:
    shown = ", ".join(people[:_NAMES_SHOWN])
    more = len(people) - _NAMES_SHOWN
    return f"{shown} +{more}" if more > 0 else shown


def _state(slug: str, code: str, stored: set[str], given: frozenset[str]) -> str:
    if slug == SUPER_ROLE:
        return "every"
    if code in stored:
        return "given"
    return "included" if code in given else "no"


class RoleRightsReader:
    """Rows are worked out from the roles and the declared rights: a few
    thousand at most, so filtering and sorting happen here."""

    def _all(self, ctx: ListContext, only: UUID | None = None) -> list[dict[str, Any]]:
        catalogue = active_permissions()
        codes = _rights()
        holders = _holders(ctx)
        stored: dict[UUID, set[str]] = {}
        for role_id, code in ctx.db.execute(
            select(RoleRight.role_id, RoleRight.code).where(
                RoleRight.tenant_id == ctx.tenant_id
            )
        ):
            stored.setdefault(role_id, set()).add(code)
        rows = []
        for role in _roles(ctx):
            if only is not None and role.id != only:
                continue
            given = codes_of_roles(ctx.db, ctx.tenant_id, (role.slug,))
            own = stored.get(role.id, set())
            people = holders.get(role.id, [])
            for code in codes:
                spec = catalogue.require(code)
                state = _state(role.slug, code, own, given)
                label, tone = _STATES[state]
                rows.append(
                    {
                        "id": f"{role.id}:{code}",
                        "role": role.name,
                        "area": _area(code),
                        "right": spec.description,
                        "code": code,
                        "state": {"label": label, "tone": tone},
                        "reason_needed": "Yes" if spec.held_by_nobody else "",
                        "holders": len(people),
                        "people": _names(people),
                        # never drawn
                        "state_code": state,
                        "role_id": str(role.id),
                        "retired": role.retired_at is not None,
                    }
                )
        return rows

    def _matching(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        role = query.filter_value("role")
        area = query.filter_value("area")
        state = query.filter_value("state")
        needle = (query.search or "").strip().casefold()
        rows = [
            row
            for row in self._all(ctx)
            if (not role or row["role_id"] == role)
            and (not area or row["area"] == area)
            and (not state or row["state_code"] == state)
            and (
                not needle
                or any(
                    needle in row[key].casefold() for key in ("role", "right", "code")
                )
            )
        ]
        by = query.sort_by if query.sort_by in ("role", "area", "right") else "role"
        rows.sort(
            key=lambda row: (row[by], row["role"], row["area"], row["code"]),
            reverse=query.sort_dir == "desc",
        )
        return rows

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._matching(ctx, query)[query.offset : query.offset + query.per_page]

    def count(self, ctx: ListContext, query: Any) -> int:
        return len(self._matching(ctx, query))

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        return self._matching(ctx, query)[:limit]

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return sorted(row["id"] for row in self._matching(ctx, query))[:limit]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> Mapping[str, Mapping[str, Any]]:
        wanted = set(ids)
        return {row["id"]: row for row in self._all(ctx) if row["id"] in wanted}


def _split(record_id: str) -> tuple[UUID, str] | None:
    role, _, code = record_id.partition(":")
    try:
        found = UUID(role)
    except ValueError:
        return None
    return (found, code) if active_permissions().is_declared(code) else None


def _read(ctx: ListContext, record_id: str) -> str | None:
    parts = _split(record_id)
    if parts is None:
        return None
    role_id, code = parts
    slug = ctx.db.scalar(
        select(Role.slug)
        .where(Role.tenant_id == ctx.tenant_id, Role.id == role_id)
        .with_for_update()
    )
    if slug is None:
        return None
    stored = set(
        ctx.db.scalars(
            select(RoleRight.code).where(
                RoleRight.tenant_id == ctx.tenant_id, RoleRight.role_id == role_id
            )
        )
    )
    return _state(slug, code, stored, codes_of_roles(ctx.db, ctx.tenant_id, (slug,)))


_REFUSED = T("access_admin.refused.role_right", "This role cannot be changed this way")
_REASON = T("access_admin.refused.role_right_reason", "This right needs a reason")
_LAST = T(
    "access_admin.refused.last_administrator",
    "This would leave nobody to administer the company",
)


def _change(command: Any) -> Any:
    def run(
        ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
    ) -> None:
        parts = _split(record_id)
        if parts is None:
            raise ActionRefused(_REFUSED)
        role_id, code = parts
        reason = str(values.get("reason", "")).strip()
        if (
            command is give_right
            and active_permissions().require(code).held_by_nobody
            and not reason
        ):
            raise ActionRefused(_REASON)
        try:
            command(
                ctx.db,
                tenant_id=ctx.tenant_id,
                role_id=role_id,
                code=code,
                actor_party_id=UUID(ctx.actor_id),
                reason=reason,
            )
        except LastAdministratorRefusal as exc:
            raise ActionRefused(_LAST) from exc
        except RoleRightsRefusal as exc:
            raise ActionRefused(_REFUSED) from exc

    return run


def _holding(ctx: ListContext, record: Mapping[str, Any]) -> Mapping[str, int]:
    return {"holders": record["holders"]}


_WHY = ActionField(
    "reason", T("access_admin.field.reason", "Reason"), "textarea", max_length=400
)


def column(key: str, label: str, kind: str = "text", **how: Any) -> ColumnSpec:
    return ColumnSpec(key, T(f"access_admin.col.{key}", label), True, kind=kind, **how)


CATALOGUE = ColumnCatalogueSpec(
    LIST,
    (
        column("role", "Role", sortable=True, priority=1),
        column("area", "Area", sortable=True),
        column("right", "Right", sortable=True, priority=1),
        column("state", "Has it", "status", priority=1),
        column("holders", "People", "number"),
        column("people", "Who", priority=3),
        column("reason_needed", "Needs a reason", priority=3),
        column("code", "Code", priority=3),
    ),
    default_sort="role",
    page_size=50,
    page_sizes=(25, 50, 100),
)


def _role_options(ctx: ListContext) -> list[tuple[str, str]]:
    return [(str(role.id), role.name) for role in _roles(ctx)]


def _area_options(ctx: ListContext) -> list[tuple[str, str]]:
    return [(area, area) for area in sorted({_area(code) for code in _rights()})]


LIST_SPEC = ListSpec(
    code=LIST,
    title=T("access_admin.list.role_rights", "Rights of roles"),
    route=ROUTE,
    read=READ,
    columns=LIST,
    reader=RoleRightsReader(),
    version=VersionSpec(of=lambda row: row["state_code"], read=_read),
    filters=(
        FilterSpec(
            "role", T("access_admin.filter.role", "Role"), options=_role_options
        ),
        FilterSpec(
            "area", T("access_admin.filter.area", "Area"), options=_area_options
        ),
        FilterSpec(
            "state",
            T("access_admin.filter.state", "Has it"),
            options=(
                ("given", T("access_admin.state.given", "Given")),
                ("included", T("access_admin.state.included", "Included")),
                ("no", T("access_admin.state.no", "Not given")),
            ),
        ),
    ),
    actions=(
        ActionSpec(
            "give",
            T("access_admin.action.give_right", "Give"),
            MANAGE,
            _change(give_right),
            fields=(_WHY,),
            confirm_self=True,  # one right at a time, with the own code
            confirm=T(
                "access_admin.action.give_right.effect",
                "Everybody with the role gets the right.",
            ),
            counted=T(
                "access_admin.action.give_right.counted",
                "People who get this right through the role: {holders}.",
            ),
            counts=_holding,
            applies_to=lambda row: row["state_code"] in ("no", "included")
            and not row["retired"],
            unavailable=_REFUSED,
            refusals=(_REFUSED, _REASON),
        ),
        ActionSpec(
            "take",
            T("access_admin.action.take_right", "Take away"),
            MANAGE,
            _change(take_right),
            tone="negative",
            fields=(_WHY,),
            bulk=True,
            confirm=T(
                "access_admin.action.take_right.effect",
                "Everybody with the role loses the right, unless another role "
                "or right gives it.",
            ),
            counted=T(
                "access_admin.action.take_right.counted",
                "People with the role: {holders}.",
            ),
            counts=_holding,
            applies_to=lambda row: row["state_code"] == "given",
            unavailable=_REFUSED,
            refusals=(_REFUSED, _LAST),
        ),
    ),
)

LISTS: Final = (LIST_SPEC,)

__all__ = ["CATALOGUE", "LISTS", "LIST", "PATH", "READ", "ROUTE"]
