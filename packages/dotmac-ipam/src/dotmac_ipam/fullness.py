"""How full each address range is, for the list and the range's page."""

from __future__ import annotations

from collections.abc import Sequence
from ipaddress import ip_network
from typing import Any
from uuid import UUID

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from dotmac_ipam.models import (
    IPAssignment,
    IpPool,
    IPv4Address,
    Ipv6DelegatedPrefix,
)
from dotmac_ipam.prefixes import delegation_length


def _size(cidr: str, delegated: int) -> int | None:
    """How many can be given: hosts of an IPv4 range, delegated ranges of an
    IPv6 one. ``None`` where that can't be told."""
    try:
        network = ip_network(cidr, strict=False)
    except ValueError:
        return None
    if network.version == 4:
        total = network.num_addresses
        return total - 2 if network.prefixlen < 31 else total
    if delegated < network.prefixlen:
        return None
    return 2 ** (delegated - network.prefixlen)


def fullness(
    db: Session, scope: Any, ids: Sequence[UUID], viewer: object
) -> dict[UUID, str]:
    ids = list(ids)
    given = (
        select(IPAssignment.id)
        .where(
            IPAssignment.tenant_id == scope.tenant_id,
            IPAssignment.ipv4_address_id == IPv4Address.id,
            IPAssignment.is_active,
        )
        .correlate(IPv4Address)
    )
    used: dict[UUID, int] = dict(
        db.execute(
            select(IPv4Address.pool_id, func.count())
            .where(
                IPv4Address.tenant_id == scope.tenant_id,
                IPv4Address.pool_id.in_(ids),
                or_(
                    IPv4Address.is_reserved,
                    IPv4Address.held_until.is_not(None),
                    exists(given),
                ),
            )
            .group_by(IPv4Address.pool_id)
        ).all()
    )
    for pool_id, count in db.execute(
        select(Ipv6DelegatedPrefix.pool_id, func.count())
        .where(
            Ipv6DelegatedPrefix.tenant_id == scope.tenant_id,
            Ipv6DelegatedPrefix.pool_id.in_(ids),
            Ipv6DelegatedPrefix.state != "available",
        )
        .group_by(Ipv6DelegatedPrefix.pool_id)
    ).all():
        used[pool_id] = used.get(pool_id, 0) + count
    found: dict[UUID, str] = {}
    for pool in db.execute(
        select(IpPool.id, IpPool.cidr, IpPool.delegation_prefix_length).where(
            IpPool.tenant_id == scope.tenant_id, IpPool.id.in_(ids)
        )
    ).all():
        # the size the allocator gives out, chosen on the range or not
        size = _size(pool.cidr, delegation_length(pool))
        count = used.get(pool.id, 0)
        found[pool.id] = (
            f"{count} of {size} ({count * 100 // size}%)" if size else f"{count} given"
        )
    return found
