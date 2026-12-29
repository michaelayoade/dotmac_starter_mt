"""The flow that reads finance's answers about claims, for an application that
composes it. Off until a person turns it on.

``with_claims_paid_elsewhere(module)``: this application has the claims; only
with this can they be paid by another. This file is the link to the integrator
and to "Staff from another system": nothing else in expenses knows either.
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

from dotmac_expenses import claim_sending
from dotmac_expenses.claim_port import Payer, install_payer


def answering(db: Any, tenant_id: UUID) -> set[str]:
    """The applications whose answers have been read here: the flow is on and a
    read of the list has succeeded."""
    flow = claim_sending.ANSWERS_FLOW
    found = set()
    for connection_id in local.connections_of(db, tenant_id, flow):
        installation = db.get(installations(tenant_id), connection_id)
        if installation is None:
            continue
        read = connections.lists_of(db, installation).get(flow)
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


PAYER: Final = Payer(answering, staff_id)
install_payer(PAYER)

ANSWERS: Final = FlowSpec(
    code=claim_sending.ANSWERS_FLOW,
    label=LocalizedText(
        "expenses.flow.claim_answers", "What finance did with staff claims"
    ),
    connector_key="app_feed",
    capability_id="app.feed.changes.v1",
    resource=claim_sending.ANSWERS_FLOW,
    source_application="",
    apply=claim_sending.take_answer,
    record_kinds=(),
    one_connection=True,
)


def with_claims_paid_elsewhere(base: Any) -> Any:
    """``base`` is the expenses module as the application composes it."""
    return replace(
        base,
        links=(
            *base.links,
            LinkRef(
                "dotmac_expenses.claim_feed:answers_link",
                ("expenses", "integration", "staff_workspace"),
            ),
        ),
    )


answers_link: Final = ModuleManifest(
    code="expenses_claim_answers",
    version="0.1.0",
    joins=("expenses", "integration", "staff_workspace"),
    effects=("none",),
    contributions=(Contribution(FLOW_POINT, ANSWERS),),
)

__all__ = [
    "ANSWERS",
    "PAYER",
    "answering",
    "answers_link",
    "staff_id",
    "with_claims_paid_elsewhere",
]
