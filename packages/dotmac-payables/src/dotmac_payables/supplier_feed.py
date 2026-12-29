"""Suppliers another application keeps, read through the integrator.

An application that receives them composes ``with_suppliers(module)``. This file
is the link to the integrator: nothing else in payables knows it. Each arrives
as an offer; a person says what it is.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Final
from uuid import UUID

from dotmac_integration import connections, mapping
from dotmac_integration.flows import FLOW_POINT, FlowSpec
from dotmac_integration.planes import installations
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_payables.records import OfferStanding, SupplierOffer
from dotmac_payables.supplier_offers import KIND
from dotmac_payables.supplier_port import Integrator, install_integrator

_SIZES: Final = (("name", 200), ("email", 320), ("phone", 80))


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


def _reading_from(db: Any, tenant_id: UUID, application: str) -> Any:
    return connections.reading_from(db, tenant_id, application)


def _source_of(db: Any, tenant_id: UUID, installation_id: UUID) -> str:
    installation = db.get(installations(tenant_id), installation_id)
    if installation is None:
        return ""
    held = connections.current_revision(db, installation)
    config = {} if held is None else held.config_json or {}
    return str(config.get("source_application") or "")


install_integrator(Integrator(_link, _correct, _reading_from, _source_of))


def take(db: Any, record: Any) -> None:
    """The flow's ``apply``: kept as an offer, never made into anything here."""
    said = record.payload
    if said.get("deleted"):
        return
    sent = said["record"]
    # e-mail and phone are absent where the key may not read them
    values = {
        field: str(sent[field] or "")[:size] or None
        for field, size in _SIZES
        if field in sent
    }
    offer = db.scalar(
        select(SupplierOffer)
        .where(
            SupplierOffer.tenant_id == record.tenant_id,
            SupplierOffer.installation_id == record.installation_id,
            SupplierOffer.other_id == str(said["id"]),
        )
        .with_for_update()
    )
    if offer is None:
        db.add(
            SupplierOffer(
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


SUPPLIERS: Final = FlowSpec(
    code="suppliers",
    label=LocalizedText("payables.flow.suppliers", "Suppliers"),
    connector_key="app_feed",
    capability_id="app.feed.changes.v1",
    resource="suppliers",
    source_application="",
    apply=take,
    record_kinds=(),
)


def with_suppliers(base: Any) -> Any:
    """``base`` is the payables module as the application composes it."""
    return replace(
        base,
        links=(
            *base.links,
            LinkRef(
                "dotmac_payables.supplier_feed:module", ("payables", "integration")
            ),
        ),
    )


module: Final = ModuleManifest(
    code="payables_feed",
    version="0.1.0",
    joins=("payables", "integration"),
    effects=("none",),
    contributions=(
        Contribution(FLOW_POINT, SUPPLIERS),
        # who says what a supplier offer is may take the match back
        Contribution(
            mapping.OWNERS_POINT,
            mapping.MappingOwner(KIND, "payables.supplier_offer.change"),
        ),
    ),
)

__all__ = ["SUPPLIERS", "module", "take", "with_suppliers"]
