"""The code that lets a server in ends after a restore (D-1582): a restore
within its fifteen minutes makes a used one unused, and whoever holds it could
put in their own server's key."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from dotmac_kernel.app_keys import register_link_end_hook

from dotmac_deployment_control.enrolment import CODE_LIFETIME
from dotmac_deployment_control.models import ServerEnrolment


def end_server_codes(connection: Any, before: datetime | None) -> int:
    table: Any = ServerEnrolment.__table__
    if not sa.inspect(connection).has_table(table.name, schema=table.schema):
        return 0
    statement = sa.update(table).where(table.c.code_hash.is_not(None))
    if before is not None:
        statement = statement.where(table.c.expires_at < before + CODE_LIFETIME)
    return connection.execute(statement.values(code_hash=None)).rowcount


register_link_end_hook(end_server_codes)

__all__ = ["end_server_codes"]
