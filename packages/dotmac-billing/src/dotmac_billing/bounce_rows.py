"""Which rows of a payment that did not come in still count. Imported by the
reading side and the money side alike, so it stands on the models only."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import aliased

from dotmac_billing import models


def bounce_stands() -> Any:
    """Condition on ``BouncedMoney``: the entry that took the money is not
    reversed. A row from before it was kept names no entry and stands."""
    row, undone = models.BouncedMoney, aliased(models.PostingGroup)
    return ~(
        select(undone.id)
        .where(
            undone.tenant_id == row.tenant_id,
            undone.reverses_group_id == row.posting_group_id,
        )
        .exists()
    )
