"""How many visits were made through an outage's tickets. A visit made from the
outage itself carries no ticket and is not among them. Runs while outages,
ticketing and work_orders all do."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_ticketing.models import TicketLinkRow
from dotmac_ticketing.screens.points import OUTAGE_LINK
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_network_assurance.definitions import VISITS_THROUGH

#: The right to read visits, without which their number is not said.
VISITS_READ = "work_orders.visit.read"


class _ThroughTickets:
    right = VISITS_READ

    def count(
        self, db: Session, tenant_id: UUID, incident_ids: Sequence[UUID]
    ) -> dict[UUID, int]:
        found = db.execute(
            select(TicketLinkRow.ref_id, func.count(WorkOrder.id.distinct()))
            .join(WorkOrder, WorkOrder.ticket_id == TicketLinkRow.ticket_id)
            .where(
                TicketLinkRow.tenant_id == tenant_id,
                WorkOrder.tenant_id == tenant_id,
                TicketLinkRow.kind == OUTAGE_LINK,
                TicketLinkRow.ref_id.in_(list(incident_ids)),
            )
            .group_by(TicketLinkRow.ref_id)
        )
        counted = {incident: int(number) for incident, number in found}
        return {incident: counted.get(incident, 0) for incident in incident_ids}


module = ModuleManifest(
    code="network_assurance_ticket_visits",
    version="0.1.0a1",
    core=False,
    joins=("network_assurance", "ticketing", "work_orders"),
    effects=("none",),
    contributions=(
        Contribution(
            VISITS_THROUGH,
            Partner("network_assurance_ticket_visits", _ThroughTickets()),
        ),
    ),
)

__all__ = ["module"]
