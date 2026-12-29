"""``with_their_purchasing``: composed to receive another application's purchases.

A file of its own, which imports no other module: the link to the integrator is
named by a text and the flow stays in ``their_orders_feed``, so this loads without the
integrator.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from dotmac_kernel.doctype_resource import resource, with_resources
from dotmac_kernel.lists import FilterSpec
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_procurement import their_orders as _their_orders  # noqa: F401 - declares it
from dotmac_procurement.models import TheirOrder


def with_their_purchasing(base: Any) -> Any:
    """``base`` is the procurement module as the application composes it."""
    composed = replace(
        base,
        links=(
            *base.links,
            LinkRef(
                "dotmac_procurement.their_orders_feed:module",
                ("procurement", "integration"),
            ),
        ),
        relations=(
            *base.relations,
            RelationSpec(
                "their_orders",
                LocalizedText("procurement.relation.theirs", "Purchasing there"),
                of="project",
                list_code="procurement.their_order",
                filter="project_id",
            ),
        ),
    )
    of_project = FilterSpec(
        "project_id",
        LocalizedText("procurement.filter.their_project", "Project"),
        record="project",
    )
    return with_resources(
        composed, resource(TheirOrder, changes=False, filter_words=(of_project,))
    )


__all__ = ["with_their_purchasing"]
