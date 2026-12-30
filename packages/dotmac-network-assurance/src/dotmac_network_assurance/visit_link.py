"""A visit made from an outage, by work_orders's own command: one that stands at a
time however many customers the outage touches, and only ever a draft. Who plans
visits may make it, and so may who holds the right to ask for one. Runs while
both modules do."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_work_orders.definitions import VISIT_CHANGE
from dotmac_work_orders.lifecycle import TERMINAL_STATUSES, Status
from dotmac_work_orders.schemas import CreateWorkOrder
from dotmac_work_orders.service import create_work_order, visit_numbered

from dotmac_network_assurance.definitions import (
    ASK_VISIT,
    VISIT_ASKED,
    VISIT_OVER,
    VISIT_STANDS,
)
from dotmac_network_assurance.service import held_for_visit, note_visit_asked


class _Visits:
    def choices(self, ctx: ListContext) -> list[tuple[str, str]]:
        may = ctx.can(VISIT_CHANGE) or ctx.can(ASK_VISIT)
        return [("visit", "Visit")] if may else []

    def open(self, ctx: ListContext, kind: str, incident_id: UUID, title: str) -> None:
        outage, asked = held_for_visit(ctx.db, ctx.tenant_id, incident_id)
        if outage.resolved_at is not None:
            raise ActionRefused(VISIT_OVER)
        base = f"outage-{incident_id.hex[:16]}"
        last = visit_numbered(ctx.db, ctx.tenant_id, asked[-1] if asked else base)
        if last is not None and Status(last.status) not in TERMINAL_STATUSES:
            raise ActionRefused(VISIT_STANDS)
        times = len(asked) or int(last is not None)  # one made before asks were noted
        number = f"{base}-{times + 1}" if times else base
        key = f"outage:{incident_id}" + (f":{times + 1}" if times else "")
        create_work_order(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=CreateWorkOrder(
                public_id=number,
                title=outage.summary[:200],
                status=Status.DRAFT,
                priority="high",
                work_type="outage",
                idempotency_key=key,
            ),
        )
        note_visit_asked(
            ctx.db,
            tenant_id=ctx.tenant_id,
            incident_id=incident_id,
            actor_ref=ctx.actor_id,
            visit=number,
            now=ctx.now,
        )
        # the line a person reads on the outage's page
        write_audit_event(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_type="user",
            actor_id=ctx.actor_id,
            action=VISIT_ASKED,
            entity_type="incident",
            entity_id=str(incident_id),
            occurred_at=ctx.now,
            details={"visit": number},
        )


module = ModuleManifest(
    code="network_assurance_visits",
    version="0.1.0a1",
    core=False,
    joins=("network_assurance", "work_orders"),
    effects=("none",),
    contributions=(
        Contribution(
            "network_assurance.follow_up",
            Partner("network_assurance_visits", _Visits()),
        ),
    ),
)

__all__ = ["module"]
