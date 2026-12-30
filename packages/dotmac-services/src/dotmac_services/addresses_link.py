"""Fixed addresses and ranges of services, from the address ranges. Runs exactly
when services and addresses both run; without it a service is run with none."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from dotmac_ipam import (
    AllocateAddress,
    AllocateDelegatedPrefix,
    HandOverSubject,
    ReleaseDelegatedPrefix,
    ReleaseForSubject,
    SetAsideDelegatedPrefix,
    allocate_address,
    allocate_delegated_prefix,
    delegated_prefix_for,
    hand_over_subject,
    mark_held,
    release_delegated_prefix,
    release_for_subject,
    routed_prefixes_of,
    set_aside_delegated_prefix,
)
from dotmac_ipam.errors import IpamError
from dotmac_ipam.models import IPAssignment, IpPool, IPv4Address, Ipv6DelegatedPrefix
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_services import ports
from dotmac_services.contracts import ServiceStatus
from dotmac_services.models import ServiceInstance
from dotmac_services.ports import AddressRefused


def _left_by(service_id: UUID) -> UUID:
    """The second holder of the ranges a service left at a move."""
    return uuid5(NAMESPACE_URL, f"services:left-range:{service_id}")


def _old_range_days(db: Session, tenant_id: UUID) -> int:
    return int(
        resolve_value(db, "services", "move.old_range_days", tenant_id=tenant_id) or 0
    )


class Addresses:
    """Fixed addresses of services, from the address ranges."""

    def ranges(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
        rows = db.scalars(
            select(IpPool).where(
                IpPool.tenant_id == tenant_id,
                IpPool.is_active.is_(True),
                IpPool.purpose == "customer",
                IpPool.ip_version == "ipv4",
            )
        )
        return [(str(row.id), row.name) for row in rows]

    def give(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        customer_id: UUID | None,
        range_id: UUID,
    ) -> str:
        if str(range_id) not in {found for found, _ in self.ranges(db, tenant_id)}:
            raise AddressRefused("not a customer range")
        try:
            given = allocate_address(
                db,
                tenant_id=tenant_id,
                command=AllocateAddress((range_id,), service_id, customer_id),
            )
        except IpamError as error:
            raise AddressRefused(str(error.code)) from None
        return str(given.address)

    def prefix_ranges(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
        rows = db.scalars(
            select(IpPool).where(
                IpPool.tenant_id == tenant_id,
                IpPool.is_active.is_(True),
                IpPool.purpose == "customer",
                IpPool.ip_version == "ipv6",
            )
        )
        return [(str(row.id), row.name) for row in rows]

    def give_prefix(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        customer_id: UUID | None,
        range_id: UUID,
    ) -> str:
        offered = {found for found, _ in self.prefix_ranges(db, tenant_id)}
        if customer_id is None or str(range_id) not in offered:
            raise AddressRefused("no customer or not a customer range")
        try:
            given = allocate_delegated_prefix(
                db,
                tenant_id=tenant_id,
                command=AllocateDelegatedPrefix(range_id, customer_id, service_id),
            )
        except IpamError as error:
            raise AddressRefused(str(error.code)) from None
        return str(given.prefix)

    def release(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        reason: str,
        *,
        keep_left: bool = False,
    ) -> None:
        left = () if keep_left else (_left_by(service_id),)
        for holder in (service_id, *left):
            release_delegated_prefix(
                db,
                tenant_id=tenant_id,
                command=ReleaseDelegatedPrefix(subscription_id=holder),
            )
        release_for_subject(
            db,
            tenant_id=tenant_id,
            command=ReleaseForSubject(reason=reason, subscription_id=service_id),
        )

    def sites(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
        names: dict[str, list[str]] = {}
        for pool in db.scalars(
            select(IpPool)
            .where(
                IpPool.tenant_id == tenant_id,
                IpPool.is_active.is_(True),
                IpPool.purpose == "customer",
                IpPool.site_ref.is_not(None),
            )
            .order_by(IpPool.name)
        ):
            names.setdefault(str(pool.site_ref), []).append(pool.name)
        return [(site, ", ".join(found)[:120]) for site, found in names.items()]

    def _held(
        self, db: Session, tenant_id: UUID, service_id: UUID
    ) -> list[tuple[str, str, UUID | None]]:
        """``(family, what is held, the site of its range)``."""
        v4 = db.execute(
            select(IPv4Address.address, IpPool.site_ref)
            .join(IPAssignment, IPAssignment.ipv4_address_id == IPv4Address.id)
            .join(IpPool, IpPool.id == IPv4Address.pool_id)
            .where(
                IPAssignment.tenant_id == tenant_id,
                IPAssignment.subscription_id == service_id,
                IPAssignment.is_active.is_(True),
            )
        ).all()
        _, prefix = self.of_service(db, tenant_id, service_id)
        # said as a range; kept as its network and its length
        network, _, length = (prefix or "").partition("/")
        v6 = (
            []
            if prefix is None
            else db.execute(
                select(Ipv6DelegatedPrefix.prefix, IpPool.site_ref)
                .join(IpPool, IpPool.id == Ipv6DelegatedPrefix.pool_id)
                .where(
                    Ipv6DelegatedPrefix.tenant_id == tenant_id,
                    Ipv6DelegatedPrefix.prefix == network,
                    Ipv6DelegatedPrefix.prefix_length == int(length),
                )
            ).all()
        )
        return [("ipv4", str(a), site) for a, site in v4] + [
            ("ipv6", str(a), site) for a, site in v6
        ]

    def after_move(
        self, db: Session, tenant_id: UUID, service_id: UUID, new_site: UUID | None
    ) -> str | None:
        held = self._held(db, tenant_id, service_id)
        if not held:
            return ""
        if new_site is None:
            return None
        days = _old_range_days(db, tenant_id)
        said = [
            f"{what} stays."
            if site == new_site
            else f"{what} is released {days} days after installation; "
            "a new one is reserved."
            if family == "ipv6" and days
            else f"{what} is released at installation; a new one is reserved."
            for family, what, site in held
        ]
        return " ".join(said)

    def _pools(self, db: Session, tenant_id: UUID, family: str, site: UUID) -> list:
        return list(
            db.scalars(
                select(IpPool.id)
                .where(
                    IpPool.tenant_id == tenant_id,
                    IpPool.is_active.is_(True),
                    IpPool.purpose == "customer",
                    IpPool.ip_version == family,
                    IpPool.site_ref == site,
                )
                .order_by(IpPool.name)
            )
        )

    def site_name(self, db: Session, tenant_id: UUID, site: UUID) -> str | None:
        return ports.site_name(db, tenant_id, site)

    def held_by(self, db: Session, tenant_id: UUID, holder: UUID) -> str | None:
        """What is set aside for a move: the address, the IPv6 range, or both."""
        address = self._held_v4(db, tenant_id, holder)
        _, prefix = self.of_service(db, tenant_id, holder)
        return ", ".join(filter(None, (address, prefix))) or None

    def _held_v4(self, db: Session, tenant_id: UUID, holder: UUID) -> str | None:
        found = db.scalar(
            select(IPv4Address.address)
            .join(IPAssignment, IPAssignment.ipv4_address_id == IPv4Address.id)
            .where(
                IPAssignment.tenant_id == tenant_id,
                IPAssignment.subscription_id == holder,
                IPAssignment.is_active.is_(True),
            )
        )
        return None if found is None else str(found)

    def hold(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        holder: UUID,
        new_site: UUID,
    ) -> str:
        """Taken by ipam's own allocation, under the move's id, so nobody else
        is given it: both families, in one step."""
        away = {
            family
            for family, _, site in self._held(db, tenant_id, service_id)
            if site != new_site
        }
        service = db.get(ServiceInstance, service_id)
        customer = None if service is None else service.customer_id
        nested = db.begin_nested()
        try:
            for family in sorted(away):
                pools = self._pools(db, tenant_id, family, new_site)
                if not pools:
                    raise AddressRefused("no range at the new place")
                if family == "ipv4":
                    if self._held_v4(db, tenant_id, holder) is None:
                        allocate_address(
                            db,
                            tenant_id=tenant_id,
                            command=AllocateAddress(
                                tuple(pools), holder, None, mark_primary=False
                            ),
                        )
                elif self.of_service(db, tenant_id, holder)[1] is None:
                    self._first_prefix(db, tenant_id, holder, customer, pools)
        except (AddressRefused, IpamError) as error:
            nested.rollback()
            return str(getattr(error, "code", error))
        mark_held(
            db,
            tenant_id=tenant_id,
            subscription_id=holder,
            until=ports.hold_until(db, tenant_id, holder),
        )
        nested.commit()
        return ""

    def _first_prefix(
        self,
        db: Session,
        tenant_id: UUID,
        holder: UUID,
        customer_id: UUID | None,
        pools: list,
    ) -> None:
        for pool in pools:
            try:
                self.give_prefix(db, tenant_id, holder, customer_id, pool)
                return
            except AddressRefused:
                if pool == pools[-1]:
                    raise

    def free(self, db: Session, tenant_id: UUID, holder: UUID) -> None:
        release_delegated_prefix(
            db,
            tenant_id=tenant_id,
            command=ReleaseDelegatedPrefix(subscription_id=holder),
        )
        release_for_subject(
            db,
            tenant_id=tenant_id,
            command=ReleaseForSubject(reason="move withdrawn", subscription_id=holder),
        )

    def relocate(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        customer_id: UUID | None,
        new_site: UUID,
        holder: UUID | None = None,
    ) -> str:
        """Through ipam's own commands only, in one step: all or nothing."""
        away = {
            family
            for family, _, site in self._held(db, tenant_id, service_id)
            if site != new_site
        }
        if not away:
            return ""
        nested = db.begin_nested()
        try:
            days = _old_range_days(db, tenant_id)
            if "ipv6" in away and days:
                # before the hand-over, which would free the old range at once
                set_aside_delegated_prefix(
                    db,
                    tenant_id=tenant_id,
                    command=SetAsideDelegatedPrefix(
                        service_id,
                        _left_by(service_id),
                        datetime.now(UTC) + timedelta(days=days),
                    ),
                )
            handed: tuple[str, ...] = ()
            if holder is not None:
                try:
                    # the very addresses and ranges held, the IPv6 range too
                    handed = hand_over_subject(
                        db,
                        tenant_id=tenant_id,
                        command=HandOverSubject(
                            holder, service_id, customer_id, "moved"
                        ),
                    )
                except IpamError as error:
                    # nothing held any more: the ordinary road
                    if str(error.code) != "ipam.nothing_held":
                        raise AddressRefused(str(error.code)) from None
            done = {"ipv6" if ":" in one else "ipv4" for one in handed}
            for family in sorted(away - done):
                # every range of the new place: a full one is not the last word
                pools = self._pools(db, tenant_id, family, new_site)
                if not pools:
                    raise AddressRefused("no range at the new place")
                if family == "ipv4":
                    release_for_subject(
                        db,
                        tenant_id=tenant_id,
                        command=ReleaseForSubject(
                            reason="moved", subscription_id=service_id
                        ),
                    )
                    try:
                        allocate_address(
                            db,
                            tenant_id=tenant_id,
                            command=AllocateAddress(
                                tuple(pools), service_id, customer_id
                            ),
                        )
                    except IpamError as error:
                        raise AddressRefused(str(error.code)) from None
                    continue
                release_delegated_prefix(
                    db,
                    tenant_id=tenant_id,
                    command=ReleaseDelegatedPrefix(subscription_id=service_id),
                )
                self._first_prefix(db, tenant_id, service_id, customer_id, pools)
        except AddressRefused:
            nested.rollback()
            return "Waiting: no free address range at the new place"
        nested.commit()
        return ""

    def free_left(
        self, db: Session, tenant_id: UUID, service_id: UUID, now: datetime
    ) -> None:
        for prefix_id in db.scalars(
            select(Ipv6DelegatedPrefix.id).where(
                Ipv6DelegatedPrefix.tenant_id == tenant_id,
                Ipv6DelegatedPrefix.subscription_id == _left_by(service_id),
                Ipv6DelegatedPrefix.held_until <= now,
            )
        ).all():
            release_delegated_prefix(
                db,
                tenant_id=tenant_id,
                command=ReleaseDelegatedPrefix(prefix_id=prefix_id),
            )

    def of_service(
        self, db: Session, tenant_id: UUID, service_id: UUID
    ) -> tuple[str | None, str | None]:
        address = db.scalar(
            select(IPv4Address.address)
            .join(IPAssignment, IPAssignment.ipv4_address_id == IPv4Address.id)
            .where(
                IPAssignment.tenant_id == tenant_id,
                IPAssignment.subscription_id == service_id,
                IPAssignment.is_active.is_(True),
            )
            .limit(1)
        )
        prefix = delegated_prefix_for(
            db, tenant_id=tenant_id, subscription_id=service_id
        )
        return (
            None if address is None else str(address),
            None if prefix is None else str(prefix),
        )

    def routes_of(
        self, db: Session, service: ServiceInstance
    ) -> tuple[tuple[str, int], ...]:
        """Extra routed blocks, by Sub's rule: the service's own, else those of
        a customer with this one service that name none."""
        services = db.scalar(
            select(func.count()).where(
                ServiceInstance.tenant_id == service.tenant_id,
                ServiceInstance.customer_id == service.customer_id,
                ServiceInstance.status != ServiceStatus.TERMINATED,
            )
        )
        return routed_prefixes_of(
            db,
            tenant_id=service.tenant_id,
            subscription_id=service.id,
            subscriber_id=service.customer_id if services == 1 else None,
        )


module = ModuleManifest(
    code="services_addresses",
    version="0.1.0",
    joins=("services", "ipam"),
    effects=("none",),
    contributions=(
        Contribution(ports.ADDRESSES_POINT, Partner("services_addresses", Addresses())),
    ),
)

__all__ = ["Addresses", "module"]
