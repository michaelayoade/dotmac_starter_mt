"""The asking side's link to the integrator and to "Staff from another system",
for an application that composes ``with_requests_to_another_store(module)``.

Nothing else in inventory knows either. The flows start off.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Final
from uuid import UUID

from dotmac_integration import connections, local
from dotmac_integration.flows import FLOW_POINT, FlowSpec
from dotmac_integration.planes import installations
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_staff_workspace.staff_feed.records import StaffOffer
from sqlalchemy import select

from dotmac_inventory import store_request_port
from dotmac_inventory.store_request_answers import take_answer

#: The flow that reads what the asked application answers, and its list.
ANSWERS_FLOW: Final = "store_request_answers"


def answering(db: Any, tenant_id: UUID) -> set[str]:
    """The applications whose answers have been read here: the flow is on and a
    read of the list has succeeded."""
    found = set()
    for connection_id in local.connections_of(db, tenant_id, ANSWERS_FLOW):
        installation = db.get(installations(tenant_id), connection_id)
        if installation is None:
            continue
        read = connections.lists_of(db, installation).get(ANSWERS_FLOW)
        if read is None or read.last_success_at is None:
            continue
        revision = connections.current_revision(db, installation)
        config = {} if revision is None else revision.config_json or {}
        if name := config.get("source_application"):
            found.add(str(name))
    return found


def staff_id(db: Any, tenant_id: UUID, application: str, party_id: UUID) -> str | None:
    """Their id of this person, by the link a person made; two ids are none."""
    theirs = list(connections.reading_from(db, tenant_id, application))
    found = set(
        db.scalars(
            select(StaffOffer.other_id).where(
                StaffOffer.tenant_id == tenant_id,
                StaffOffer.installation_id.in_(theirs),
                StaffOffer.user_party_id == party_id,
            )
        )
    )
    return found.pop() if len(found) == 1 else None


ROAD: Final = store_request_port.Road(answering, staff_id)
store_request_port.install(ROAD)


ANSWERS: Final = FlowSpec(
    code=ANSWERS_FLOW,
    label=LocalizedText(
        "inventory.flow.store_request_answers",
        "What another system's store did with our requests",
    ),
    connector_key="app_feed",
    capability_id="app.feed.changes.v1",
    resource=ANSWERS_FLOW,
    source_application="",
    apply=take_answer,
    record_kinds=(),
    one_connection=True,
)


def with_requests_to_another_store(base: Any) -> Any:
    """``base`` is the inventory module as the application composes it."""
    return replace(
        base,
        links=(
            *base.links,
            LinkRef(
                "dotmac_inventory.store_request_feed:asking_link",
                ("inventory", "integration", "staff_workspace"),
            ),
        ),
    )


asking_link: Final = ModuleManifest(
    code="inventory_store_asking",
    version="0.1.0",
    joins=("inventory", "integration", "staff_workspace"),
    effects=("none",),
    contributions=(Contribution(FLOW_POINT, ANSWERS),),
)

__all__ = [
    "ANSWERS",
    "ANSWERS_FLOW",
    "ROAD",
    "answering",
    "asking_link",
    "staff_id",
    "with_requests_to_another_store",
]
