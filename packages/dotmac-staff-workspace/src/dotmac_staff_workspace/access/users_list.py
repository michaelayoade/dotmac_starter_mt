"""The users, and the roles they hold, as the shared lists. Every change is the
service's own command, so what it refuses is refused on this road too: one's own
account, the last administrator, a right the person doing it does not hold."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import one_time_links
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.field_cleaning import clean_email
from dotmac_kernel.lists import (
    ActionField,
    ActionSpec,
    FieldErrors,
    FilterSpec,
    ListContext,
    ListSpec,
    SaidRefusal,
    VersionSpec,
)
from dotmac_kernel.models import (
    Party,
    PartyPerson,
    PartyRoleGrant,
    PartyType,
    Role,
    Tenant,
)
from dotmac_kernel.page_addresses import sign_in_address
from dotmac_kernel.record_actions import ShownOnce, give
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from sqlalchemy import func, or_, select

from dotmac_staff_workspace.access import people, service
from dotmac_staff_workspace.access.ended import ended_among
from dotmac_staff_workspace.access.roles import sod_warnings

USERS: Final = "access_admin.users"
USERS_ROUTE: Final = "list"
USERS_PATH: Final = ""
HELD: Final = "access_admin.roles_held"
HELD_ROUTE: Final = "roles_held"
HELD_PATH: Final = "/grants"
READ: Final = "access_admin.users.read"
MANAGE: Final = "access_admin.users.manage"
REVOKE: Final = "access_admin.users.revoke"
GRANTS: Final = "access_admin.grants.manage"
#: The facet the staff sign in on.
_STAFF_SIGN_IN: Final = "staff_admin"

_REFUSALS: Final = (BadRequestError, ConflictError, NotFoundError)


def _uuid(raw: object) -> UUID | None:
    try:
        return UUID(str(raw))
    except ValueError:
        return None


def _who(ctx: ListContext) -> tuple[Tenant, Party]:
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    actor = ctx.db.get(Party, UUID(ctx.actor_id))
    if tenant is None or actor is None:
        raise SaidRefusal("Sign in again")
    return tenant, actor


def _person(record_id: str) -> UUID:
    found = _uuid(record_id)
    if found is None:
        raise SaidRefusal("User not found")
    return found


def _said[R](call: Callable[[], R]) -> R:
    """The service's refusal in its own words."""
    try:
        return call()
    except _REFUSALS as exc:
        raise SaidRefusal(str(exc)) from exc


class _Reader:
    """A list over one statement whose rows carry an ``id``."""

    def _statement(self, ctx: ListContext, query: Any = None) -> Any:
        raise NotImplementedError

    def _order(self, query: Any) -> tuple[Any, ...]:
        raise NotImplementedError

    def _shown(self, ctx: ListContext, rows: Sequence[Any]) -> list[dict[str, Any]]:
        raise NotImplementedError

    def _named(self, ctx: ListContext, ids: Sequence[str]) -> Any:
        raise NotImplementedError

    def _window(
        self, ctx: ListContext, query: Any, offset: int, limit: int
    ) -> list[dict[str, Any]]:
        statement = self._statement(ctx, query).order_by(*self._order(query))
        return self._shown(
            ctx, ctx.db.execute(statement.offset(offset).limit(limit)).all()
        )

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._window(ctx, query, query.offset, query.per_page)

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        return self._window(ctx, query, 0, limit)

    def count(self, ctx: ListContext, query: Any) -> int:
        held = self._statement(ctx, query).subquery()
        return ctx.db.scalar(select(func.count()).select_from(held)) or 0

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [row["id"] for row in self._window(ctx, query, 0, limit)]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> Mapping[str, Mapping[str, Any]]:
        rows = ctx.db.execute(self._named(ctx, ids)).all()
        return {row["id"]: row for row in self._shown(ctx, rows)}


def _matches(statement: Any, query: Any) -> Any:
    needle = (getattr(query, "search", "") or "").strip()
    if not needle:
        return statement
    return statement.where(
        or_(
            Party.display_name.icontains(needle, autoescape=True),
            Party.email.icontains(needle, autoescape=True),
        )
    )


class UsersReader(_Reader):
    def _statement(self, ctx: ListContext, query: Any = None) -> Any:
        statement = (
            select(Party.id, Party.display_name, Party.email, Party.is_active)
            # only who can be opened: the person's page needs the personal row
            .join(PartyPerson, PartyPerson.party_id == Party.id)
            .where(
                Party.tenant_id == ctx.tenant_id,
                Party.party_type == PartyType.person,
            )
        )
        return _matches(statement, query)

    def _order(self, query: Any) -> tuple[Any, ...]:
        by = Party.email if query.sort_by == "address" else Party.display_name
        return (by.desc() if query.sort_dir == "desc" else by.asc(), Party.id)

    def _named(self, ctx: ListContext, ids: Sequence[str]) -> Any:
        wanted = [found for found in map(_uuid, ids) if found is not None]
        return self._statement(ctx).where(Party.id.in_(wanted))

    def _shown(self, ctx: ListContext, rows: Sequence[Any]) -> list[dict[str, Any]]:
        held: dict[UUID, list[str]] = {}
        for party_id, slug in ctx.db.execute(
            select(PartyRoleGrant.party_id, Role.slug)
            .join(
                Role,
                (Role.tenant_id == PartyRoleGrant.tenant_id)
                & (Role.id == PartyRoleGrant.role_id),
            )
            .where(
                PartyRoleGrant.tenant_id == ctx.tenant_id,
                PartyRoleGrant.party_id.in_([row.id for row in rows]),
            )
            .order_by(Role.slug)
        ):
            held.setdefault(party_id, []).append(slug)
        # said, not refused: seen beside the roles, before one is given
        ended = ended_among(ctx.db, ctx.tenant_id, [row.id for row in rows])
        #: named beside the person, before and after their access ends
        keys: dict[UUID, list[str]] = {}
        for key in people.connection_keys_in_use(ctx.db, ctx.tenant_id):
            if key.made_by_party_id is not None:
                keys.setdefault(key.made_by_party_id, []).append(key.label)
        return [
            {
                "id": str(row.id),
                "person": row.display_name,
                "address": row.email or "",
                "roles": ", ".join(held.get(row.id, ())),
                "clash": ", ".join(
                    f"{a} with {b}"
                    for a, b in (
                        w.roles for w in sod_warnings(set(held.get(row.id, ())))
                    )
                ),
                "keys": ", ".join(keys.get(row.id, ())),
                "employment": "Ended" if row.id in ended else "",
                "status": "Active" if row.is_active else "Inactive",
                "active": row.is_active,
            }
            for row in rows
        ]


class HeldReader(_Reader):
    """One line for each role somebody holds. Its id is ``person:role``."""

    def _statement(self, ctx: ListContext, query: Any = None) -> Any:
        tid = ctx.tenant_id
        statement = (
            select(
                PartyRoleGrant.party_id,
                PartyRoleGrant.role_id,
                PartyRoleGrant.created_at,
                Party.display_name,
                Role.slug,
            )
            .join(
                Party,
                (Party.tenant_id == PartyRoleGrant.tenant_id)
                & (Party.id == PartyRoleGrant.party_id),
            )
            .join(
                Role,
                (Role.tenant_id == PartyRoleGrant.tenant_id)
                & (Role.id == PartyRoleGrant.role_id),
            )
            .where(
                PartyRoleGrant.tenant_id == tid, Party.party_type == PartyType.person
            )
        )
        person = query.filter_value("person") if query is not None else None
        if person:
            # Anything but an id shows nothing, never everybody's.
            statement = statement.where(PartyRoleGrant.party_id == _uuid(person))
        return _matches(statement, query)

    def _order(self, query: Any) -> tuple[Any, ...]:
        by = Role.slug if query.sort_by == "role" else Party.display_name
        first = by.desc() if query.sort_dir == "desc" else by.asc()
        return (first, PartyRoleGrant.party_id, PartyRoleGrant.role_id)

    def _named(self, ctx: ListContext, ids: Sequence[str]) -> Any:
        pairs = []
        for one in ids:
            person, _, role = one.partition(":")
            if _uuid(person) and _uuid(role):
                pairs.append(
                    (PartyRoleGrant.party_id == _uuid(person))
                    & (PartyRoleGrant.role_id == _uuid(role))
                )
        statement = self._statement(ctx)
        return statement.where(or_(*pairs)) if pairs else statement.where(False)

    def _shown(self, ctx: ListContext, rows: Sequence[Any]) -> list[dict[str, Any]]:
        return [
            {
                "id": f"{row.party_id}:{row.role_id}",
                "person": row.display_name,
                "role": row.slug,
                "since": company_day(ctx.db, ctx.tenant_id, row.created_at).isoformat(),
            }
            for row in rows
        ]


def _user_version(ctx: ListContext, record_id: str) -> str | None:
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
    found = UsersReader().records(ctx, [record_id]).get(record_id)
    return None if found is None else _user_row_version(found)


def _user_row_version(row: Mapping[str, Any]) -> str:
    return f"{row['status']}|{row['roles']}"


def _held_version(ctx: ListContext, record_id: str) -> str | None:
    found = HeldReader().records(ctx, [record_id]).get(record_id)
    return None if found is None else str(found["since"])


def _readable(address: str) -> None:
    """Refuses at the box what is no e-mail address, with everything typed."""
    try:
        clean_email(address)
    except ValueError:
        said = T("access_admin.refused.address", service.NOT_AN_ADDRESS)
        raise FieldErrors({"address": said}) from None


def _new_user(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> str:
    tenant, actor = _who(ctx)
    address = str(values.get("address") or "").strip()
    given = str(values.get("given_name") or "").strip()
    family = str(values.get("family_name") or "").strip()
    if not (given and family and "@" in address):
        raise SaidRefusal("Email, first name and last name are required")
    _readable(address)
    made = _said(
        lambda: service.create_user(
            ctx.db,
            tenant,
            actor,
            email=address,
            first_name=given,
            last_name=family,
        )
    )
    return str(made.user.id)


def _role_options(ctx: ListContext) -> list[tuple[str, str]]:
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    assert tenant is not None
    return [
        (str(role.id) if role.id else f"code:{role.slug}", role.slug)
        for role in service.list_roles(ctx.db, tenant)
        if not role.retired
    ]


def _give(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    tenant, actor = _who(ctx)
    chosen = str(values.get("role") or "")
    slug = chosen.removeprefix("code:") if chosen.startswith("code:") else None
    role_id = None if slug else _uuid(chosen)
    if not slug and role_id is None:
        raise SaidRefusal("Invalid role")
    person = _person(record_id)
    _said(
        lambda: service.grant_role(
            ctx.db,
            tenant,
            actor,
            party_id=person,
            role_id=role_id,
            code_slug=slug,
            reason=str(values.get("reason") or "")[:400],
        )
    )


def _take(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    tenant, actor = _who(ctx)
    person, _, role = record_id.partition(":")
    _said(
        lambda: service.revoke_grant(
            ctx.db,
            tenant,
            actor,
            party_id=_person(person),
            role_id=_person(role),
            reason=str(values.get("reason") or "")[:400],
        )
    )


def _on_user(command: Callable[..., Any]) -> Callable[..., None]:
    def run(
        ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
    ) -> None:
        tenant, actor = _who(ctx)
        person = _person(record_id)
        _said(lambda: command(ctx.db, tenant, actor, party_id=person))

    return run


def _sign_in(ctx: ListContext) -> str:
    address = sign_in_address(ctx.db, ctx.tenant_id, _STAFF_SIGN_IN)
    if not address:
        raise SaidRefusal("Set this app's address on the Health screen first")
    return address


def _send(purpose: str) -> Callable[..., None]:
    def run(
        ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
    ) -> None:
        tenant, actor = _who(ctx)
        person, address = _person(record_id), _sign_in(ctx)
        _said(
            lambda: people.send_link(
                ctx.db,
                tenant,
                actor,
                person,
                purpose=purpose,
                sign_in_url=address,
            )
        )

    return run


def _new_code(reset: bool) -> Callable[..., None]:
    def run(
        ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
    ) -> None:
        tenant, actor = _who(ctx)
        person = _person(record_id)
        if reset:
            _said(lambda: people.reset_second_step(ctx.db, tenant, actor, person))
        code = _said(lambda: people.enrolment_code(ctx.db, tenant, actor, person))
        give("enrolment_code", lambda: ShownOnce("Enrolment code", code))

    return run


def _column(key: str, label: str, **how: Any) -> ColumnSpec:
    return ColumnSpec(key, T(f"access_admin.col.{key}", label), True, **how)


def _field(name: str, label: str, **how: Any) -> ActionField:
    return ActionField(name, T(f"access_admin.field.{name}", label), **how)


def _action(code: str, label: str, right: str, command: Any, **how: Any) -> ActionSpec:
    return ActionSpec(
        code, T(f"access_admin.action.{code}", label), right, command, **how
    )


def _effect(code: str, words: str) -> T:
    return T(f"access_admin.action.{code}.effect", words)


USERS_CATALOGUE = ColumnCatalogueSpec(
    USERS,
    (
        _column("person", "Person", sortable=True, priority=1),
        _column("address", "Email", sortable=True, priority=2),
        _column("roles", "Roles", priority=3),
        _column("clash", "Clash", priority=3),
        _column("keys", "Connection keys seen", priority=3),
        _column("employment", "Employment", priority=3),
        _column("status", "Status", priority=2),
    ),
    default_sort="person",
    page_size=25,
    page_sizes=(25, 50, 100),
)

HELD_CATALOGUE = ColumnCatalogueSpec(
    HELD,
    (
        _column("person", "Person", sortable=True, priority=1),
        _column("role", "Role", sortable=True, priority=1),
        _column("since", "Since", priority=2),
    ),
    default_sort="person",
    page_size=25,
    page_sizes=(25, 50, 100),
)

USERS_LIST = ListSpec(
    code=USERS,
    title=T("access_admin.list.users", "Users and access"),
    route=USERS_ROUTE,
    read=READ,
    columns=USERS,
    reader=UsersReader(),
    row_page=("detail", "party_id"),
    version=VersionSpec(of=_user_row_version, read=_user_version),
    actions=(
        _action(
            "new_user",
            "New user",
            MANAGE,
            _new_user,
            on="list",
            confirm_self=True,  # a new user is given Staff
            fields=(
                _field("address", "Email", kind="email", required=True),
                _field("given_name", "First name", required=True),
                _field("family_name", "Last name", required=True),
            ),
        ),
        _action(
            "give_role",
            "Give a role",
            GRANTS,
            _give,
            fields=(
                _field(
                    "role",
                    "Role",
                    kind="select",
                    options=_role_options,
                    required=True,
                ),
                _field("reason", "Reason", max_length=400),
            ),
            confirm_self=True,
            applies_to=lambda row: row["active"],
        ),
        _action(
            "send_invitation",
            "Send invitation",
            MANAGE,
            _send(one_time_links.INVITATION),
            confirm_self=True,
            applies_to=lambda row: row["active"],
        ),
        _action(
            "send_password_link",
            "Send password link",
            MANAGE,
            _send(one_time_links.PASSWORD_RESET),
            confirm_self=True,
            applies_to=lambda row: row["active"],
        ),
        _action(
            "enrolment_code",
            "Make enrolment code",
            MANAGE,
            _new_code(False),
            confirm_self=True,
            shows_once=True,
            applies_to=lambda row: row["active"],
        ),
        _action(
            "reset_second_step",
            "Reset second step and make a code",
            MANAGE,
            _new_code(True),
            confirm_self=True,
            shows_once=True,
            confirm=_effect(
                "reset_second_step",
                "Their second step is removed and their sessions end.",
            ),
            applies_to=lambda row: row["active"],
        ),
        _action(
            "deactivate",
            "Deactivate",
            MANAGE,
            _on_user(service.deactivate_user),
            confirm=_effect(
                "deactivate",
                "Sign-in is off and sessions end. The roles are kept.",
            ),
            applies_to=lambda row: row["active"],
        ),
        _action(
            "reactivate",
            "Reactivate",
            MANAGE,
            _on_user(service.reactivate_user),
            confirm_self=True,
            confirm=_effect("reactivate", "The held roles take effect again."),
            applies_to=lambda row: not row["active"],
        ),
        _action(
            "leaver_revoke",
            "Revoke all access",
            REVOKE,
            _on_user(service.leaver_revoke),
            tone="negative",
            confirm=_effect(
                "leaver_revoke", "Every role and every session is removed."
            ),
        ),
    ),
)

HELD_LIST = ListSpec(
    code=HELD,
    title=T("access_admin.list.roles_held", "Roles held"),
    route=HELD_ROUTE,
    read=READ,
    columns=HELD,
    reader=HeldReader(),
    filters=(FilterSpec("person", T("access_admin.filter.person", "Person")),),
    version=VersionSpec(of=lambda row: str(row["since"]), read=_held_version),
    actions=(
        _action(
            "take_role",
            "Take away",
            GRANTS,
            _take,
            tone="negative",
            fields=(_field("reason", "Reason", max_length=400),),
            confirm=_effect("take_role", "The person loses what the role gives."),
        ),
    ),
)

LISTS: Final = (USERS_LIST, HELD_LIST)
CATALOGUES: Final = (USERS_CATALOGUE, HELD_CATALOGUE)

__all__ = [
    "CATALOGUES",
    "HELD_LIST",
    "HELD_PATH",
    "HELD_ROUTE",
    "LISTS",
    "READ",
    "USERS_LIST",
    "USERS_PATH",
    "USERS_ROUTE",
]
