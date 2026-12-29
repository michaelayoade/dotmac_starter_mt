"""``with_their_work``: composed to receive another application's work orders.

A file of its own, which imports no other module: the link to the integrator is
named by a text and the flow stays in ``their_work_feed``, so this loads without the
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

from dotmac_work_orders import their_work as _their_work  # noqa: F401 - declares it
from dotmac_work_orders.models import TheirVisit


def with_their_work(base: Any) -> Any:
    """``base`` is the work orders module as the application composes it."""
    composed = replace(
        base,
        links=(
            *base.links,
            LinkRef(
                "dotmac_work_orders.their_work_feed:module",
                ("work_orders", "integration"),
            ),
        ),
        relations=(
            *base.relations,
            RelationSpec(
                "their_visits",
                LocalizedText("work_orders.relation.theirs", "Work orders there"),
                of="project",
                list_code="work_orders.their_visit",
                filter="project_id",
            ),
        ),
    )
    of_project = FilterSpec(
        "project_id",
        LocalizedText("work_orders.filter.their_project", "Project"),
        record="project",
    )
    return with_resources(
        composed, resource(TheirVisit, changes=False, filter_words=(of_project,))
    )


__all__ = ["with_their_work"]
