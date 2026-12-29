"""What goes with a service another customer takes over. Said before the press
and done in it, while the service is still the first customer's. Runs exactly
when services and subscriptions both run; customers, which services stands on,
keeps the address. Other modules give their part at ``services.hand_over``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from dotmac_customers import addresses, addresses_seen
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner, active_contributions
from dotmac_kernel.lists import FieldErrors, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.places import Place
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_subscriptions.actions import TAKE_OVER_POINT
from dotmac_subscriptions.settings import TAKE_OVER_DAYS
from sqlalchemy import Row, select

from dotmac_services.contracts import ServiceStatus
from dotmac_services.models import ServiceInstance
from dotmac_services.ports import HAND_OVER_POINT
from dotmac_services.running import say_handing_over

_THEIRS = LocalizedText(
    "services.take_over.address", "Choose one of the new customer's addresses"
)
_ELSEWHERE = LocalizedText(
    "services.take_over.elsewhere",
    "That address is in another area: the equipment stays where it is",
)


def _parts() -> list[Any]:
    """In the order of their codes: requests are called off before visits."""
    found = [
        entry
        for entry in active_contributions(HAND_OVER_POINT)
        if isinstance(entry, Partner)
    ]
    return [entry.target for entry in sorted(found, key=lambda e: e.code)]


def _service(
    ctx: ListContext, subscription_id: UUID, *, lock: bool = False
) -> ServiceInstance | None:
    query = select(ServiceInstance).where(
        ServiceInstance.tenant_id == ctx.tenant_id,
        ServiceInstance.subscription_id == subscription_id,
        ServiceInstance.status != ServiceStatus.TERMINATED,
    )
    return ctx.db.scalar(query.with_for_update() if lock else query)


def _address(ctx: ListContext, address_id: UUID) -> Row[Any] | None:
    seen = addresses_seen(ctx.tenant_id)
    return ctx.db.execute(
        seen.where(seen.selected_columns.id == address_id)
    ).one_or_none()


def _said(ctx: ListContext, row: Row[Any]) -> str:
    place = ctx.db.get(Place, row.area_id)
    street = " ".join(filter(None, (row.house_number, row.street)))
    return ", ".join(filter(None, (street, row.postcode, place and place.name)))


def _address_for(
    ctx: ListContext,
    old: Row[Any],
    customer_id: UUID,
    values: Mapping[str, Any],
) -> UUID:
    """The one of theirs that was chosen, else a new one of theirs at the same
    place. The equipment stays where it hangs, so one of theirs in another area
    is refused. The former customer's directions and name for it are not
    copied."""
    if str(values.get("address_from") or "") == "address_theirs":
        chosen = str(values.get("their_address") or "")
        row = _address(ctx, UUID(chosen)) if chosen else None
        if row is None or row.account_id != customer_id or not row.in_use:
            raise FieldErrors({"their_address": _THEIRS})
        if row.area_id != old.area_id:
            raise FieldErrors({"their_address": _ELSEWHERE})
        return UUID(str(row.id))
    common = {"scope": TenantScope(ctx.tenant_id), "actor": UUID(ctx.actor_id)}
    made = addresses.add_address(
        ctx.db,
        account_id=customer_id,
        use_code=old.use_code,
        values=addresses.AddressValues(
            area_id=old.area_id,
            street=old.street,
            house_number=old.house_number,
            postcode=old.postcode,
        ),
        **common,
    )
    if old.latitude is not None:
        addresses.set_pin(
            ctx.db,
            address_id=made.id,
            latitude=old.latitude,
            longitude=old.longitude,
            **common,
        )
    return made.id


class Road:
    def preview(
        self, ctx: ListContext, subscription_id: UUID, new_customer: UUID | None
    ) -> Sequence[tuple[str, str]]:
        service = _service(ctx, subscription_id)
        if service is None:
            return ()
        spec = TAKE_OVER_DAYS
        days = int(
            str(resolve_value(ctx.db, spec.domain, spec.key, tenant_id=ctx.tenant_id))
        )
        rows = [
            ("Service", "Goes over with its addresses and device"),
            (
                "Login, where it has one",
                "New password: the router loses its connection until it is set",
            ),
        ]
        if service.activated_at is not None:
            rows.append(
                (
                    "Until their subscription is active",
                    f"Runs for {days} day(s)" if days else "Held",
                )
            )
        if service.address_id is not None:
            old = _address(ctx, service.address_id)
            if old is not None:
                rows.append(("Installed at", _said(ctx, old)))
            if new_customer is not None:
                seen = addresses_seen(ctx.tenant_id)
                column = seen.selected_columns
                theirs = ctx.db.execute(
                    seen.where(
                        column.account_id == new_customer,
                        column.in_use.is_(True),
                        column.area_id == old.area_id,
                    )
                )
                rows.extend(
                    ("An address of theirs at the same place", _said(ctx, a))
                    for a in theirs
                )
        for part in _parts():
            rows.extend(part.preview(ctx, service.id, subscription_id))
        return rows

    def carry(
        self,
        ctx: ListContext,
        subscription_id: UUID,
        new_customer: UUID,
        values: Mapping[str, Any],
        *,
        key: str,
    ) -> None:
        """Before the old subscription ends, in the same save."""
        service = _service(ctx, subscription_id, lock=True)
        if service is None:
            return
        parts = _parts()
        # asked of everybody before anybody calls anything off
        told = [
            word
            for part in parts
            for word in part.told(ctx, service.id, subscription_id)
        ]
        for part in parts:
            part.carry(ctx, service.id, subscription_id, new_customer, key=key)
        if service.address_id is not None:
            old = _address(ctx, service.address_id)
            if old is not None and old.account_id != new_customer:
                service.address_id = _address_for(ctx, old, new_customer, values)
        ctx.db.flush()
        say_handing_over(ctx.db, service, told)


module = ModuleManifest(
    code="services_take_over",
    version="0.1.0",
    joins=("services", "subscriptions"),
    effects=("none",),
    contributions=(
        Contribution(TAKE_OVER_POINT, Partner("services_take_over", Road())),
    ),
)

__all__ = ["Road", "module"]
