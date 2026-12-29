"""The daily totals as a list another application reads through the integrator.

The kernel's change list, like any other: a machine key with the read scope,
and only totals of its own company. Nothing is sent from here. The key needs the
one scope ``billing.daily_total.read`` and no other right.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    publish_router,
)
from dotmac_posting_contracts import DAILY_TOTAL_WORDS

from dotmac_billing import models

RESOURCE: Final = "daily_totals"
READ_SCOPE: Final = "billing.daily_total.read"
_FIELDS: Final = frozenset(DAILY_TOTAL_WORDS)


def _said(row: Any) -> Mapping[str, Any]:
    return {**row.content, "checksum": row.checksum}


DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=models.DailyTotalMade,
    scopes=ResourceScopes(read=READ_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
    deleted_at_column=None,  # a total is never removed
    sealed=_FIELDS - {"checksum"},
)
router = publish_router(DECLARATION, fields=_FIELDS)

__all__ = ["DECLARATION", "READ_SCOPE", "RESOURCE", "router"]
