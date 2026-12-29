"""A device that will not come back, where the customer pays: charged once, by
a press; the charge taken back only after the device came in. Billing is a
stand-in here; what it does is in unit/test_device_charge_app. Written new, not
run."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_pon_access import service
from dotmac_pon_access.contracts import DeviceCharge
from dotmac_pon_access.models import Ont

from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.test_whose_router import _router


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


class _Billing:
    def __init__(self) -> None:
        self.raised: list[UUID] = []
        self.taken_back: list[UUID] = []
        self.standing = True

    def price(self, ctx: object, serial: str, service_ref: str) -> DeviceCharge:
        return DeviceCharge(Decimal("100.00"), "NGN", "standard", True, uuid4())

    def raise_charge(self, ctx: object, row: Ont) -> str:
        self.raised.append(row.id)
        return "charge"

    def stands(self, ctx: object, row: Ont) -> bool:
        return self.standing

    def take_back(self, ctx: object, row: Ont) -> None:
        self.taken_back.append(row.id)


def _receive(ctx: object, ont_id: UUID) -> None:
    service.receive_ont_back(
        ctx.db,
        tenant_id=ctx.tenant_id,
        ont_id=ont_id,
        actor_ref=ctx.actor_id,
        now=ctx.now,
    )


def test_charged_once_and_taken_back_after_it_came_in(cast: Cast, monkeypatch) -> None:
    billing = _Billing()
    on = [True]
    monkeypatch.setattr(service, "_charging", lambda: billing)
    monkeypatch.setattr(service, "_CHARGED", [lambda db, tenant: on[0]])
    held = Held()
    with cast.staff("network", frozenset({"pon_access.customer_device.change"})) as ctx:
        ours = _router(ctx, f"C{held.run[:8]}", str(uuid4()), None)
        row = ctx.db.get(Ont, ours)
        with pytest.raises(service.NothingToCharge):
            service.charge_for(ctx, ont_id=ours)  # it is with its customer
        service.take_back_ont(
            ctx.db,
            tenant_id=ctx.tenant_id,
            ont_id=ours,
            reason="Swapped",
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
        service.not_coming_back(ctx, ont_id=ours, reason="Lost")
        assert row.to_charge is True
        assert billing.raised == [], "never by itself"
        on[0] = False
        with pytest.raises(service.NothingToCharge):
            service.charge_for(ctx, ont_id=ours)
        on[0] = True
        service.charge_for(ctx, ont_id=ours)
        assert row.charge_amount == Decimal("100.00")
        with pytest.raises(service.NothingToCharge):
            service.charge_for(ctx, ont_id=ours)
        with pytest.raises(service.NothingToCharge):
            service.nothing_to_charge(ctx, ont_id=ours)
        with pytest.raises(service.NothingToCharge):
            service.take_charge_back(ctx, ont_id=ours)  # not here yet
        billing.standing = False  # credited on the invoice itself
        service.charge_for(ctx, ont_id=ours)
        assert billing.raised == [ours, ours]
        billing.standing = True
        _receive(ctx, ours)
        service.take_charge_back(ctx, ont_id=ours)
        assert billing.taken_back == [ours]
        with pytest.raises(service.NothingToCharge):
            service.take_charge_back(ctx, ont_id=ours)
