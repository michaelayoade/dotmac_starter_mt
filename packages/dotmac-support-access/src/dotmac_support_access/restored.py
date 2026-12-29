"""Support access active in the restored data ends (D-1582): one revoked after
the backup is active again."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from dotmac_kernel.app_keys import register_link_end_hook
from sqlalchemy.orm import Session

from dotmac_support_access.models import SupportAccessGrant
from dotmac_support_access.service import revoke_grant


def end_active_grants(connection: Any, before: datetime | None) -> int:
    table: Any = SupportAccessGrant.__table__
    if not sa.inspect(connection).has_table(table.name, schema=table.schema):
        return 0
    query = sa.select(SupportAccessGrant.id).where(
        SupportAccessGrant.status == "active"
    )
    if before is not None:
        query = query.where(SupportAccessGrant.issued_at < before)
    with Session(bind=connection) as db:
        found = db.scalars(query).all()
        for grant_id in found:
            revoke_grant(
                db,
                grant_id=grant_id,
                revoked_at=datetime.now(UTC),
                actor_ref="app-keys",
                reason="database restored",
            )
    return len(found)


register_link_end_hook(end_active_grants)

__all__ = ["end_active_grants"]
