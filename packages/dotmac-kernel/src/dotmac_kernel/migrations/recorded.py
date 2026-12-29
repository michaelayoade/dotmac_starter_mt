"""The one way migrations change recorded tables: one line, not one per row.

An application's ``alembic/env.py`` gets this from
:func:`dotmac_kernel.migrations.environment.run_online_migrations`.

Migrations are then written, and released ones run, as they are. A revision
that writes rows of a recorded table leaves one line per organisation and table,
``record.migrated`` by ``changed by migration <revision>``, in its own
transaction. Without this the recorder refuses the write. SQL generated offline
and run by hand leaves no lines.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy.engine import Connection

from dotmac_kernel import audit_record

__all__ = ["recording_migrations"]


@contextmanager
def recording_migrations(connection: Connection) -> Iterator[Callable[..., None]]:
    """Yields the ``on_version_apply`` callback for this connection."""

    def on_version_apply(*, step: Any, **_: Any) -> None:
        audit_record._migration_lines(connection, str(step.up_revision_id))

    with audit_record._migrating(connection):
        yield on_version_apply
