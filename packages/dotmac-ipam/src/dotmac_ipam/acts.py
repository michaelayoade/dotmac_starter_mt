"""What a person does with addresses: give the next free one, give this one,
take it back. Each is the allocator's own command, with the range locked."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_ipam.allocator import allocate_address, assign_address, release_assignment
from dotmac_ipam.contracts import (
    AllocateAddress,
    AssignAddress,
    ReleaseAssignment,
    RetireRoutedPrefix,
    UpsertRoutedPrefix,
)
from dotmac_ipam.errors import IpamError, PoolExhausted
from dotmac_ipam.models import IPAssignment, IPv4Address, SubscriberAdditionalRoute
from dotmac_ipam.prefixes import retire_routed_prefix, upsert_routed_prefix

#: Who can hold an address. Its entries' targets have ``choices(ctx)`` ->
#: ``[(id, label)]``; the id is the service's one id.
HOLDERS: Final = "ipam.holders"
CHANGE: Final = "ipam.ip_address.change"


def word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"ipam.{code}", said)


FULL: Final = word("refused.full", "This range has no free address.")
HAS_ONE: Final = word("refused.has_one", "It already has an address.")
NEEDS_SITE: Final = word("refused.needs_site", "A range for customers needs a site.")
SITE_KEPT: Final = word(
    "refused.site_kept",
    "Addresses of this range are given. Its site stays; make a new range.",
)
OVERLAPS: Final = word("refused.overlaps", "Another range already holds these.")
NOT_FREE: Final = word("refused.not_free", "That address can't be given.")
NOT_GIVEN: Final = word("refused.not_given", "This address is given to nobody.")


def holders(ctx: ListContext) -> list[tuple[str, str]]:
    try:
        entries = active_contributions(HOLDERS)
    except ContributionError:
        return []
    return [
        choice
        for entry in entries
        for choice in entry.target.choices(ctx)  # type: ignore[attr-defined]
    ]


def _has_address(ctx: ListContext, holder: UUID) -> bool:
    return (
        ctx.db.scalar(
            select(IPAssignment.id)
            .where(
                IPAssignment.tenant_id == ctx.tenant_id,
                IPAssignment.subscription_id == holder,
                IPAssignment.ip_version == "ipv4",
                IPAssignment.is_active.is_(True),
            )
            .limit(1)
        )
        is not None
    )


def _do(command: Callable[[], object]) -> None:
    try:
        command()
    except PoolExhausted:
        raise ActionRefused(FULL) from None
    except IpamError:
        raise ActionRefused(NOT_FREE) from None


def give_next(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    holder = UUID(values["holder"])
    if _has_address(ctx, holder):
        raise ActionRefused(HAS_ONE)
    _do(
        lambda: allocate_address(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=AllocateAddress((record_id,), holder, None),
        )
    )


def give_this(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    holder = UUID(values["holder"])
    if _has_address(ctx, holder):
        raise ActionRefused(HAS_ONE)
    row = ctx.db.get(IPv4Address, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(NOT_FREE)
    _do(
        lambda: assign_address(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=AssignAddress(row.address, holder, None, pool_id=row.pool_id),
        )
    )


def take_back(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    given = ctx.db.scalar(
        select(IPAssignment.id).where(
            IPAssignment.tenant_id == ctx.tenant_id,
            IPAssignment.ipv4_address_id == record_id,
            IPAssignment.is_active.is_(True),
        )
    )
    if given is None:
        raise ActionRefused(NOT_GIVEN)
    _do(
        lambda: release_assignment(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=ReleaseAssignment(given, values["why"]),
        )
    )


NO_BLOCK: Final = word("refused.no_block", "That block can't be routed there.")


def _partners() -> list[Any]:
    try:
        entries = active_contributions(HOLDERS)
    except ContributionError:
        return []
    return [entry.target for entry in entries]  # type: ignore[attr-defined]


def holder_names(db: Any, scope: Any, ids: Any, viewer: object) -> dict[UUID, str]:
    """Whose each routed block is, for the list."""
    held = dict(
        db.execute(
            select(
                SubscriberAdditionalRoute.id, SubscriberAdditionalRoute.subscription_id
            ).where(
                SubscriberAdditionalRoute.tenant_id == scope.tenant_id,
                SubscriberAdditionalRoute.id.in_(list(ids)),
            )
        ).all()
    )
    names: dict[UUID, str] = {}
    wanted = [each for each in held.values() if each is not None]
    for partner in _partners():
        said = getattr(partner, "names", None)
        if said is not None and wanted:
            names.update(said(db, scope.tenant_id, wanted))
    return {row: names[holder] for row, holder in held.items() if holder in names}


def route_block(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """A block routed to one service, sent to its login with it."""
    holder = UUID(values["holder"])
    customer = None
    for partner in _partners():
        asked = getattr(partner, "customer", None)
        if asked is not None and customer is None:
            customer = asked(ctx.db, ctx.tenant_id, holder)
    if customer is None:
        raise ActionRefused(NO_BLOCK)
    try:
        return upsert_routed_prefix(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=UpsertRoutedPrefix(
                subscriber_id=customer,
                subscription_id=holder,
                cidr=values["cidr"],
                metric=int(values.get("metric") or 1),
                source="manual",
            ),
        ).id
    except IpamError:
        raise ActionRefused(NO_BLOCK) from None


def end_block(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(SubscriberAdditionalRoute, record_id)
    if row is None or row.tenant_id != ctx.tenant_id or not row.is_active:
        raise ActionRefused(NO_BLOCK)
    retire_routed_prefix(
        ctx.db,
        tenant_id=ctx.tenant_id,
        command=RetireRoutedPrefix(row.subscriber_id, row.cidr),
    )
