"""A code a web chat visitor was sent before a restore is worth nothing
(D-1582). The chat itself stays with its browser."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from dotmac_kernel.app_keys import register_link_end_hook

from dotmac_inbox.models import WebChat

#: The longest a code can work (`webchat.code_minutes`): every code sent before
#: ``before`` runs out before this much after it.
LONGEST_CODE = timedelta(minutes=30)


def end_visitor_codes(connection: Any, before: datetime | None) -> int:
    table: Any = WebChat.__table__
    if not sa.inspect(connection).has_table(table.name, schema=table.schema):
        return 0
    statement = sa.update(table).where(table.c.code_digest != "")
    if before is not None:
        statement = statement.where(table.c.code_until < before + LONGEST_CODE)
    return connection.execute(
        statement.values(code_digest="", code_until=None)
    ).rowcount


register_link_end_hook(end_visitor_codes)

__all__ = ["end_visitor_codes"]
