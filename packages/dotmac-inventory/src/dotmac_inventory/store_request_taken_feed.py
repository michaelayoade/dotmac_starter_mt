"""The flow of another application's requests to this store, for an application
that composes ``with_requests_of_another_store(module)``. Off until a person
turns it on. This file is the asked side's link to the integrator: the pairs of
their request and our record, and of their project and ours.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Final
from uuid import UUID

from dotmac_integration import connections
from dotmac_integration.flows import FLOW_POINT, FlowSpec
from dotmac_integration.mapping import RecordLink
from dotmac_integration.mapping import link as pair
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_inventory import store_request_port, store_request_taken
from dotmac_inventory.store_request_share import RESOURCE

#: The integrator's kind for one project here and there.
_PROJECT: Final = "project"


def link(
    db: Any,
    tenant_id: UUID,
    installation_id: UUID,
    kind: str,
    own_id: str,
    other_id: str,
) -> None:
    pair(
        db,
        tenant_id=tenant_id,
        installation_id=installation_id,
        kind=kind,
        own_id=own_id,
        other_id=other_id,
    )


def project(db: Any, tenant_id: UUID, application: str, theirs: str) -> UUID | None:
    """Our project of the same pair; two are none."""
    found = set(
        db.scalars(
            select(RecordLink.own_id).where(
                RecordLink.tenant_id == tenant_id,
                RecordLink.installation_id.in_(
                    list(connections.reading_from(db, tenant_id, application))
                ),
                RecordLink.kind == _PROJECT,
                RecordLink.other_id == theirs,
                RecordLink.ended_at.is_(None),
            )
        )
    )
    return UUID(str(found.pop())) if len(found) == 1 else None


TAKER: Final = store_request_port.Taker(link, project)
store_request_port.install_taker(TAKER)


def take(db: Any, record: Any) -> None:
    """The flow's ``apply``."""
    store_request_taken.take(db, record)


REQUESTS: Final = FlowSpec(
    code=RESOURCE,
    label=LocalizedText(
        "inventory.flow.store_requests", "Requests to our store from another system"
    ),
    connector_key="app_feed",
    capability_id="app.feed.changes.v1",
    resource=RESOURCE,
    source_application="",
    apply=take,
    record_kinds=(),
    one_connection=True,
)


def with_requests_of_another_store(base: Any) -> Any:
    """``base`` is the inventory module as the application composes it."""
    return replace(
        base,
        links=(
            *base.links,
            LinkRef(
                "dotmac_inventory.store_request_taken_feed:taking_link",
                ("inventory", "integration"),
            ),
        ),
    )


taking_link: Final = ModuleManifest(
    code="inventory_store_taking",
    version="0.1.0",
    joins=("inventory", "integration"),
    effects=("none",),
    contributions=(Contribution(FLOW_POINT, REQUESTS),),
)

__all__ = [
    "REQUESTS",
    "TAKER",
    "link",
    "project",
    "taking_link",
    "with_requests_of_another_store",
]
