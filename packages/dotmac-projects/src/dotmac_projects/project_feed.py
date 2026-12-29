"""Projects another application keeps, read through the integrator.

An application that receives them composes ``with_projects(module)``. This file
is the link to the integrator: nothing else in projects knows it. Each arrives
as an offer; a person says what it is.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Final
from uuid import UUID

from dotmac_integration import mapping
from dotmac_integration.flows import FLOW_POINT, FlowSpec
from dotmac_integration.planes import installations
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_projects.project_composed import with_projects
from dotmac_projects.project_offers import (
    KIND,
    Integrator,
    OfferStanding,
    ProjectOffer,
    install_integrator,
)

_SIZES: Final = (("number", 40), ("name", 200), ("status", 24))
_DAYS: Final = ("starts_on", "due_on", "completed_on")


def _link(ctx: Any, installation_id: UUID, own_id: str, other_id: str) -> bool:
    try:
        mapping.link(
            ctx.db,
            tenant_id=ctx.tenant_id,
            installation_id=installation_id,
            kind=KIND,
            own_id=own_id,
            other_id=other_id,
        )
    except mapping.MappingConflict:
        return False
    return True


def _correct(ctx: Any, installation_id: UUID, own_id: str, reason: str) -> str:
    try:
        mapping.correct(
            ctx.db,
            tenant=ctx.db.get(Tenant, ctx.tenant_id),
            party=ctx.db.get(Party, ctx.actor.id),
            installation_id=installation_id,
            kind=KIND,
            own_id=own_id,
            other_id=None,
            reason=reason,
        )
    except mapping.MappingNotPermitted:
        return "not_permitted"
    except mapping.MappingError:
        return "no_connection"
    return ""


def _names(db: Any, tenant_id: UUID, ids: list[UUID]) -> dict[UUID, str]:
    held = installations(tenant_id)
    return dict(db.execute(select(held.id, held.name).where(held.id.in_(ids))).all())


install_integrator(Integrator(_link, _correct, _names))


def take(db: Any, record: Any) -> None:
    """The flow's ``apply``: kept as an offer, never made into anything here."""
    said = record.payload
    if said.get("deleted"):
        return
    sent = said["record"]
    values: dict[str, Any] = {
        field: str(sent.get(field) or "")[:size] or None for field, size in _SIZES
    }
    values["name"] = values["name"] or "Unnamed"
    for field in _DAYS:
        values[field] = date.fromisoformat(sent[field]) if sent.get(field) else None
    offer = db.scalar(
        select(ProjectOffer)
        .where(
            ProjectOffer.tenant_id == record.tenant_id,
            ProjectOffer.installation_id == record.installation_id,
            ProjectOffer.other_id == str(said["id"]),
        )
        .with_for_update()
    )
    if offer is None:
        db.add(
            ProjectOffer(
                tenant_id=record.tenant_id,
                installation_id=record.installation_id,
                standing=OfferStanding.WAITING,
                other_id=str(said["id"]),
                **values,
            )
        )
        return
    if all(getattr(offer, field) == value for field, value in values.items()):
        return
    for field, value in values.items():
        setattr(offer, field, value)
    if offer.standing == OfferStanding.ACCEPTED:
        offer.standing = OfferStanding.CHANGED


PROJECTS: Final = FlowSpec(
    code="projects",
    label=LocalizedText("projects.flow.projects", "Projects"),
    connector_key="app_feed",
    capability_id="app.feed.changes.v1",
    resource="projects",
    source_application="",
    apply=take,
    record_kinds=(),
)


module: Final = ModuleManifest(
    code="projects_feed",
    version="0.1.0",
    joins=("projects", "integration"),
    effects=("none",),
    contributions=(
        Contribution(FLOW_POINT, PROJECTS),
        # who says what a project offer is may take the match back
        Contribution(
            mapping.OWNERS_POINT,
            mapping.MappingOwner(KIND, "projects.project_offer.change"),
        ),
    ),
)

__all__ = ["PROJECTS", "module", "take", "with_projects"]
