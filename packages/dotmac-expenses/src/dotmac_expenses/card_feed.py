"""Where a card's lines come from the company's bank account: asked of whoever
gives them (the link with banking), never imported here."""

from __future__ import annotations

from typing import Any, Final

from dotmac_kernel.contributions import link_on, partner
from dotmac_kernel.lists import ListContext

FEED_POINT: Final = "expenses.card_feed"
LINK: Final = "expenses_banking"


def giver() -> Any:
    """Whoever links banking, whatever the switch: for what must hold anyway."""
    try:
        return partner(FEED_POINT)
    except RuntimeError:
        return None


def feed_of(ctx: ListContext) -> Any:
    """The feed, or None: no banking, the link off or nothing installed."""
    try:
        found = partner(FEED_POINT)
    except RuntimeError:
        return None
    return found if found and link_on(ctx.db, ctx.tenant_id, LINK) else None
