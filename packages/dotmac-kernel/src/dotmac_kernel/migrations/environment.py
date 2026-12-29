"""Starter's migration environment: the online half of ``alembic/env.py``.

::

    from dotmac_kernel.migrations.environment import run_online_migrations

    with connectable.connect() as connection:
        run_online_migrations(context, connection, target_metadata=target_metadata)

It configures the context, runs the migrations in one transaction and records,
one line each, the recorded tables they write
(:mod:`dotmac_kernel.migrations.recorded`). On PostgreSQL the role must see
every organisation, or nothing is run: a step that moves rows would otherwise
move none and say nothing. An ``env.py`` that runs its
migrations another way is refused by the recorder and reported by the app check.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from dotmac_kernel.migrations.recorded import recording_migrations
from dotmac_kernel.migrations.row_security import role_check

__all__ = ["changes_database", "run_online_migrations"]


def changes_database(context: Any) -> bool:
    """Whether this run is an upgrade or a downgrade. ``current``, ``revision``
    and ``check`` only read, and must neither lock nor change anything. A
    context that does not say is taken to change."""
    options = getattr(context, "context_opts", None)
    if options is None:
        options = getattr(getattr(context, "_proxy", None), "context_opts", {})
    step = options.get("fn")
    return step is None or step.__name__ in ("upgrade", "downgrade")


def grant_revision_read(connection: Connection) -> None:
    """Let the runtime logins read which revisions are applied, so that readiness
    can tell a database behind the code. Revision ids only; nothing else."""
    if connection.dialect.name != "postgresql":
        return
    connection.execute(
        text(
            """
            DO $$
            DECLARE login text;
            BEGIN
              IF to_regclass('public.alembic_version') IS NULL THEN RETURN; END IF;
              FOREACH login IN ARRAY ARRAY['app_user', 'platform_api'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = login) THEN
                  EXECUTE format(
                    'GRANT SELECT ON public.alembic_version TO %I', login);
                END IF;
              END LOOP;
            END $$
            """
        )
    )


def run_online_migrations(
    context: Any,
    connection: Connection,
    *,
    on_version_apply: tuple[Callable[..., None], ...] = (),
    before: Callable[[], None] | None = None,
    after: Callable[[], None] | None = None,
    **options: Any,
) -> None:
    """``options`` go to ``context.configure``; ``after`` runs in the
    migrations' transaction, when they have run; ``before`` ahead of them."""
    with recording_migrations(connection) as recorded:
        context.configure(
            connection=connection,
            on_version_apply=(*on_version_apply, recorded),
            **options,
        )
        with context.begin_transaction():
            if connection.dialect.name == "postgresql" and changes_database(context):
                connection.exec_driver_sql(
                    f"DO $sees$\nBEGIN{role_check('upgrade')}END\n$sees$",
                    execution_options={"no_parameters": True},
                )
            if before is not None:
                before()
            context.run_migrations()
            grant_revision_read(connection)
            if after is not None:
                after()
