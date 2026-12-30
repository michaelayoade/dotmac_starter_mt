"""What the planning rules chose for a visit, and why, on the visit's page."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.lists import ListContext
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText


def _chosen(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    # the link of visits and Workforce; the section is there only with Workforce
    from dotmac_work_orders.planning import chosen_decisions

    return chosen_decisions(ctx, record_id, limit=limit, offset=offset)


SECTION: Final = EntriesSection(
    "chosen_by_rules",
    LocalizedText("work_orders.section.chosen_by_rules", "Chosen by rules"),
    _chosen,
    read="work_orders.visit.read",
    needs_module="workforce",
)

__all__ = ["SECTION"]
