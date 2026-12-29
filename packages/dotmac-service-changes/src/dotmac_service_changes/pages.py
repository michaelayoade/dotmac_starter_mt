"""Sending a request. The framework draws the form, the price and the actions."""

from __future__ import annotations

from collections.abc import Sequence

from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_service_changes import definitions as _definitions  # noqa: F401
from dotmac_service_changes import ports
from dotmac_service_changes.models import ServiceChangeRequest
from dotmac_service_changes.picks import own_areas, own_places, own_plans, own_services
from dotmac_service_changes.requests import (
    ALREADY_INSTALLED,
    ALREADY_THERE,
    AWAITS,
    NEEDS_DAY,
    NEEDS_SITE,
    NO_ADDRESS,
    NO_CHANGE,
    ONE_OPEN,
    OTHER_CURRENCY,
    VISIT_OPEN,
    ask,
)


class _Addresses:
    """Customers' addresses with their coverage, for who may read customers."""

    def __call__(self, ctx: ListContext) -> list[tuple[str, str]]:
        return self.find(ctx, "")

    def find(self, ctx: ListContext, words: str) -> list[tuple[str, str]]:
        side = ports.services_side()
        if side is None or not ctx.can("customers.read"):
            return []
        return side.places(ctx.db, ctx.tenant_id, words)

    def named(self, ctx: ListContext, values: Sequence[str]) -> list[tuple[str, str]]:
        side = ports.services_side()
        if side is None or not ctx.can("customers.read"):
            return []
        found = [(v, side.place_label(ctx.db, ctx.tenant_id, v)) for v in values]
        return [(value, label) for value, label in found if label]

    def more(self, ctx: ListContext) -> bool:
        return len(self.find(ctx, "")) >= 50


def _sites(ctx: ListContext) -> list[tuple[str, str]]:
    side = ports.services_side()
    return [] if side is None else side.sites(ctx.db, ctx.tenant_id)


REQUEST = resource(
    ServiceChangeRequest,
    create=ask,
    sent_by=ask,
    own_picks={
        "service_said": own_services,
        "target_address_id": own_places,
        "proposed_area_id": own_areas,
        "requested_offer_reference": own_plans,
    },
    changes=False,
    ask=(
        ActionField(
            "new_address",
            LocalizedText("service_changes.ask.new_address", "New address"),
            "select",
            options=_Addresses(),
        ),
        ActionField(
            "served_site",
            LocalizedText("service_changes.ask.new_site", "New place served from"),
            "select",
            options=_sites,
        ),
    ),
    refusals=(
        NO_CHANGE,
        ONE_OPEN,
        NEEDS_SITE,
        AWAITS,
        ALREADY_THERE,
        OTHER_CURRENCY,
        NO_ADDRESS,
        VISIT_OPEN,
        NEEDS_DAY,
        ALREADY_INSTALLED,
    ),
)
RESOURCES = (REQUEST,)

__all__ = ["REQUEST", "RESOURCES"]
