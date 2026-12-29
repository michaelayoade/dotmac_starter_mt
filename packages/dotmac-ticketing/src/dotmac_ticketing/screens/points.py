"""Where other modules add to a ticket."""

from __future__ import annotations

from typing import Final

#: "There is an outage here": a ``Partner`` whose target answers
#: ``for_staff(db, tenant_id, customer_ids, holds) -> {customer_id: words}``
#: (nothing to who may not see outages) and ``for_customer(db, tenant_id,
#: customer_ids) -> [(since, words)]`` in words a customer may read. Only modules
#: that are on.
OUTAGE_POINT: Final = "ticketing.outages_now"

#: The kind of a ticket's link to the outage it came with.
OUTAGE_LINK: Final = "outage"

__all__ = ["OUTAGE_LINK", "OUTAGE_POINT"]
