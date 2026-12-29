"""Who of a company may see what in the portal: given, ended and stopped by
staff, on the composed pages. A reseller's people have no part in it.

Giving makes no sign-in; staff invite the person as anyone else. Reading is all
it opens: creating, changing and each action say their own need where they are
declared, and until one does, only the person's own accounts answer it.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final, cast
from uuid import UUID

from dotmac_kernel import portal_auth, record_actions
from dotmac_kernel.audit_record import acting
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import DONE, Answer
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionRefused, FilterSpec, ListContext
from dotmac_kernel.models import PortalAccess
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select

from dotmac_customers import commands, contacts
from dotmac_customers.contacts import end_roles, is_contact
from dotmac_customers.models import CustomerAccount, PortalRole
from dotmac_customers.points import holds_contact

GIVE: Final = "customers.portal_role.give"
_NOT_CONTACT: Final = T(
    "customers.portal_role.not_contact",
    "This person is not an active contact of this customer",
)
_HAS_IT: Final = T("customers.portal_role.has_it", "This person has it already")
_GONE: Final = T("customers.portal_role.not_found", "Not found")
_NO_SIGN_IN: Final = T("customers.portal_role.no_sign_in", "This person has no sign-in")


def _account(ctx: ListContext, account_id: Any) -> CustomerAccount:
    """Only a customer the person giving may see."""
    account = ctx.db.get(CustomerAccount, account_id) if account_id else None
    if account is None or account.tenant_id != ctx.tenant_id:
        raise ActionRefused(_GONE)
    if not ctx.can("customers.read"):
        raise ActionRefused(_GONE)
    return account


def _audit(ctx: ListContext, action: str, row: PortalRole) -> None:
    commands.audit(
        ctx.db,
        TenantScope(ctx.tenant_id),
        ctx.actor.id,
        action,
        row.account_id,
        {"person": str(row.person_party_id), "role": str(row.role)},
    )


def _give(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    account = _account(ctx, values.get("account_id"))
    person_id = cast(UUID, values.get("person_party_id"))
    role = str(values.get("role"))
    if ctx.audience != "staff" or not is_contact(
        ctx.db, ctx.tenant_id, account, person_id
    ):
        raise ActionRefused(_NOT_CONTACT)
    if ctx.db.scalar(
        select(PortalRole.id).where(
            PortalRole.tenant_id == ctx.tenant_id,
            PortalRole.account_id == account.id,
            PortalRole.person_party_id == person_id,
            PortalRole.role == role,
            PortalRole.status == "active",
        )
    ):
        raise ActionRefused(_HAS_IT)
    row = PortalRole(
        id=record_id,
        tenant_id=ctx.tenant_id,
        account_id=account.id,
        person_party_id=person_id,
        role=role,
        status="active",
    )
    ctx.db.add(row)
    ctx.db.flush()
    _audit(ctx, commands.AUDIT_ROLE_GIVE, row)
    return record_id


def _row(ctx: ListContext, record_id: UUID, right: str) -> PortalRole:
    row = ctx.db.get(PortalRole, record_id)
    if ctx.audience != "staff" or not ctx.can(right) or row is None:
        raise ActionRefused(_GONE)
    if row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_GONE)
    _account(ctx, row.account_id)
    return row


def _done(ctx: ListContext, row: PortalRole) -> Answer:
    return Answer(DONE, row.id, ctx.actor_id, datetime.now(UTC), str(row.status))


def _end(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    row: PortalRole = _row(ctx, record_id, GIVE)
    if row.status != "active" or not reason.strip():
        raise ActionRefused(_GONE)
    # imported here: the manifest stands on this file
    from dotmac_customers.manifest import module

    with acting(ctx.db, module, PortalRole, "end"):
        row.status = "ended"
        row.ended_at = datetime.now(UTC)
        row.ended_by = ctx.actor.id
        row.ended_why = reason.strip()[:500]
    _audit(ctx, commands.AUDIT_ROLE_END, row)
    return _done(ctx, row)


def lock_person(ctx: ListContext, person_id: UUID) -> None:
    contacts.lock_person(ctx.db, ctx.tenant_id, person_id)


def _access(ctx: ListContext, person_id: UUID) -> PortalAccess | None:
    return ctx.db.scalar(
        select(PortalAccess).where(
            PortalAccess.tenant_id == ctx.tenant_id,
            PortalAccess.audience == CUSTOMER,
            PortalAccess.party_id == person_id,
            PortalAccess.is_active.is_(True),
        )
    )


def _stop_sign_in(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    """The person's sign-in ends, with its sessions and sent links, whatever
    they were given."""
    row = _row(ctx, record_id, "customers.account.signin")
    lock_person(ctx, row.person_party_id)
    access = _access(ctx, row.person_party_id)
    if access is None:
        raise ActionRefused(_NO_SIGN_IN)
    portal_auth.withdraw_access(ctx.db, access)
    commands.audit(
        ctx.db,
        TenantScope(ctx.tenant_id),
        ctx.actor.id,
        commands.AUDIT_SIGN_IN,
        row.account_id,
        {"what": "stopped", "parties": [str(row.person_party_id)]},
    )
    return _done(ctx, row)


def needed_elsewhere(ctx: ListContext, person_id: UUID, account_id: UUID) -> bool:
    """Whether the person's sign-in serves anything besides this account: an
    account of their own, or a grant on another with its contact still active."""
    own = select(CustomerAccount.id).where(
        CustomerAccount.tenant_id == ctx.tenant_id,
        CustomerAccount.party_id == person_id,
        CustomerAccount.id != account_id,
    )
    other = select(PortalRole.account_id).where(
        PortalRole.tenant_id == ctx.tenant_id,
        PortalRole.person_party_id == person_id,
        PortalRole.account_id != account_id,
        PortalRole.status == "active",
        holds_contact(),
    )
    return any(ctx.db.scalar(found.limit(1)) for found in (own, other))


def given_to(ctx: ListContext, account_id: UUID) -> list[UUID]:
    return list(
        ctx.db.scalars(
            select(PortalRole.person_party_id)
            .where(
                PortalRole.tenant_id == ctx.tenant_id,
                PortalRole.account_id == account_id,
                PortalRole.status == "active",
            )
            .distinct()
        )
    )


def end_on_withdraw(ctx: ListContext, person_id: UUID, account_id: UUID) -> None:
    end_roles(
        ctx.db,
        ctx.tenant_id,
        person_id,
        "Sign-in withdrawn",
        cause="sign_in_withdrawn",
        account_id=account_id,
        by=ctx.actor.id,
    )


RESOURCES: Final = (
    resource(
        cast(Any, PortalRole),
        create=_give,
        changes=False,
        refusals=(_NOT_CONTACT, _HAS_IT, _GONE, _NO_SIGN_IN),
        # the customer's page lists by this
        filter_words=(
            FilterSpec(
                "account_id",
                T("customers.portal_role.filter.customer", "Customer"),
                common=False,
                record="customer",
            ),
        ),
    ),
)


def wire() -> None:
    record_actions.carried_by(PortalRole, "end", _end, moves_value=False, inside=True)
    record_actions.carried_by(
        PortalRole, "stop_sign_in", _stop_sign_in, moves_value=False
    )


__all__ = [
    "GIVE",
    "RESOURCES",
    "end_on_withdraw",
    "given_to",
    "lock_person",
    "needed_elsewhere",
    "wire",
]
