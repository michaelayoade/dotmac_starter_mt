"""Remote access open in the restored data ends (D-1582): one withdrawn after
the backup is open again. Shutting the device waits for the confirm like other
network work."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from dotmac_kernel.app_keys import register_link_end_hook
from sqlalchemy.orm import Session

from dotmac_remote_access.models import GIVEN, RemoteAccessGrant
from dotmac_remote_access.service import _end


def end_open_grants(connection: Any, before: datetime | None) -> int:
    table: Any = RemoteAccessGrant.__table__
    if not sa.inspect(connection).has_table(table.name, schema=table.schema):
        return 0
    query = sa.select(RemoteAccessGrant).where(RemoteAccessGrant.status.in_(GIVEN))
    if before is not None:
        query = query.where(RemoteAccessGrant.admitted_at < before)
    with Session(bind=connection) as db:
        grants = db.scalars(query).all()
        for grant in grants:
            _end(
                db,
                grant,
                reason="database restored",
                actor_ref="app-keys",
                at=datetime.now(UTC),
            )
    return len(grants)


register_link_end_hook(end_open_grants)

__all__ = ["end_open_grants"]
