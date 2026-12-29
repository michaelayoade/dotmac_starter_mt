"""A survey or rating link sent before a restore opens nothing (D-1582)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from dotmac_kernel.app_keys import register_link_end_hook

from dotmac_surveys.models import SurveyInvitation


def end_invitation_links(connection: Any, before: datetime | None) -> int:
    table: Any = SurveyInvitation.__table__
    if not sa.inspect(connection).has_table(table.name, schema=table.schema):
        return 0
    statement = sa.update(table).where(table.c.token_digest.is_not(None))
    if before is not None:
        statement = statement.where(
            sa.func.coalesce(table.c.asked_at, table.c.created_at) < before
        )
    return connection.execute(statement.values(token_digest=None)).rowcount


register_link_end_hook(end_invitation_links)

__all__ = ["end_invitation_links"]
