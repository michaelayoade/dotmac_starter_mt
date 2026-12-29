"""Whose a customer's device is: one of ours comes back, also when it was only
swapped; one the customer bought or brought never does; one that will not come
back is said so and is not given out again. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_pon_access import service
from dotmac_pon_access.contracts import AssignOnt, OntState, Owner
from dotmac_pon_access.models import Ont

from tests.scenarios.journey import Held
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _router(ctx: object, serial: str, service_ref: str, owner: str | None) -> UUID:
    made = service.add_customer_device(
        ctx.db,
        tenant_id=ctx.tenant_id,
        device_kind="router",
        serial_number=serial,
        vendor_family="Made",
        observed_at=ctx.now,
    )
    if owner:
        service.revise(
            ctx.db,
            tenant_id=ctx.tenant_id,
            model=Ont,
            record_id=made,
            changes={"owner": owner},
        )
    service.assign_ont(
        ctx.db,
        tenant_id=ctx.tenant_id,
        command=AssignOnt(
            ont_id=made,
            expected=OntState.ADMITTED,
            service_subject_ref=service_ref,
            assignment_ref=f"A-{serial}",
            assigned_at=ctx.now,
        ),
    )
    return made


def test_only_ours_comes_back(cast: Cast) -> None:
    held = Held()
    service_ref = str(uuid4())
    with cast.staff("network", frozenset({"pon_access.customer_device.change"})) as ctx:
        ours = _router(ctx, f"L{held.run[:8]}", service_ref, None)
        sold = _router(ctx, f"S{held.run[:8]}", service_ref, "sold")
        for one in (ours, sold):
            service.take_back_ont(
                ctx.db,
                tenant_id=ctx.tenant_id,
                ont_id=one,
                reason="Swapped",
                actor_ref=ctx.actor_id,
                now=ctx.now,
            )
        assert ctx.db.get(Ont, ours).due_back_since is not None
        assert ctx.db.get(Ont, sold).due_back_since is None
        later = ctx.now + timedelta(days=1)
        assert service.taken_off(
            ctx.db, ctx.tenant_id, later, ctx.now - timedelta(days=1)
        ) == [(service_ref, f"L{held.run[:8]}".upper())]

        service.not_coming_back(ctx, ont_id=ours, reason="Lost in a fire")
        row = ctx.db.get(Ont, ours)
        assert row.state == OntState.RETIRED.value
        assert row.due_back_since is None
        assert row.to_charge is False, "nobody set that the customer pays"
        assert service.whose(ctx.db, ctx.tenant_id, row.serial_number) is Owner.LENT
        with pytest.raises(service.PonAccessConflict):
            _again = service.assign_ont(
                ctx.db,
                tenant_id=ctx.tenant_id,
                command=AssignOnt(
                    ont_id=ours,
                    expected=OntState.ADMITTED,
                    service_subject_ref=service_ref,
                    assignment_ref="again",
                    assigned_at=ctx.now,
                ),
            )


def test_what_the_visit_said_fills_the_list(cast: Cast) -> None:
    held = Held()
    service_ref = str(uuid4())
    with cast.staff("network", frozenset({"pon_access.customer_device.change"})) as ctx:
        ours = _router(ctx, f"V{held.run[:8]}", service_ref, None)
        row = ctx.db.get(Ont, ours)
        service.old_device_said(ctx.db, row, "taken_along", service_ref, ctx.now)
        assert row.due_back_since is not None
        assert row.old_device_said == "taken_along"
        assert row.service_subject_ref == service_ref, "a visit releases nothing"
        later, since = ctx.now + timedelta(days=1), ctx.now - timedelta(days=1)
        assert not service.taken_off(
            ctx.db, ctx.tenant_id, later, since
        ), "with the installer: the customer is not asked for it"
        service.not_coming_back(ctx, ont_id=ours, reason="Never arrived")
        service.receive_ont_back(
            ctx.db,
            tenant_id=ctx.tenant_id,
            ont_id=ours,
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
        assert row.state == OntState.ADMITTED.value
