"""A test database that has its app key, as an installation's does.

With none recorded, everything that goes outside waits (D-1558), so a case that
sends, polls or runs such a task records one first. No key material: the row
carries only what `outside_paused` looks at.
"""

from __future__ import annotations

from dotmac_kernel import app_keys
from sqlalchemy import Engine, insert, select


def record_app_key(engine: Engine) -> None:
    table = app_keys.key_checks
    table.create(engine, checkfirst=True)  # an engine with tables of its own
    with engine.begin() as connection:
        if connection.execute(
            select(table.c.key_id).where(table.c.status == "active")
        ).first():
            return
        connection.execute(
            insert(table).values(
                key_id="ak-tests",
                app="tests",
                installation="tests",
                status="active",
                settings_check="x",
                outside_public="x",
                database_mark=app_keys.database_mark(connection),
            )
        )
