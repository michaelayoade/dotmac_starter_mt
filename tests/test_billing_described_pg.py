"""Billing is only described: no draft comes out of its models, and trying
leaves every trigger and grant as it was."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import dotmac_billing.models as billing
import pytest
import sqlalchemy as sa
from dotmac_billing.manifest import module
from dotmac_kernel.doctype import rules_of
from dotmac_kernel.migrations.draft import DraftRefused, review_draft
from dotmac_kernel.models import Base
from dotmac_kernel.planes import ModulePlaneSelection, declared_planes
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

from alembic import command
from alembic.autogenerate import produce_migrations
from alembic.config import Config
from alembic.migration import MigrationContext
from tests.owner_scratch import owner_scratch_database

SCHEMA = billing.SCHEMA
_TRIGGERS = """
SELECT c.relname, g.tgname, pg_get_triggerdef(g.oid), g.tgenabled::text,
       md5(pg_get_functiondef(g.tgfoid))
  FROM pg_trigger g JOIN pg_class c ON c.oid = g.tgrelid
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = :s AND NOT g.tgisinternal ORDER BY 1, 2
"""
_GRANTS = """
SELECT 'table', c.relname, c.relacl::text FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = :s
UNION ALL
SELECT 'column', c.relname || '.' || a.attname, a.attacl::text FROM pg_attribute a
  JOIN pg_class c ON c.oid = a.attrelid
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = :s AND a.attacl IS NOT NULL
UNION ALL
SELECT 'function', p.oid::regprocedure::text, p.proacl::text FROM pg_proc p
  JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = :s
 ORDER BY 1, 2
"""


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    with owner_scratch_database("billing") as scratch:
        old = os.environ.get("MIGRATION_DATABASE_URL")
        os.environ["MIGRATION_DATABASE_URL"] = scratch
        try:
            config = Config("alembic.ini")
            config.set_main_option(
                "version_locations",
                "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions "
                "alembic/versions "
                "packages/dotmac-billing/src/dotmac_billing/migrations/versions",
            )
            config.attributes["module_plane_selections"] = (
                ModulePlaneSelection(
                    module=module.code, planes=tuple(declared_planes(module))
                ),
            )
            command.upgrade(config, "heads")
            yield scratch
        finally:
            if old is None:
                del os.environ["MIGRATION_DATABASE_URL"]
            else:
                os.environ["MIGRATION_DATABASE_URL"] = old


def _held(conn: Connection) -> tuple[list[tuple], list[tuple]]:
    said = {"s": SCHEMA}
    return (
        [tuple(r) for r in conn.execute(text(_TRIGGERS), said)],
        [tuple(r) for r in conn.execute(text(_GRANTS), said)],
    )


def _script(conn: Connection, metadata: sa.MetaData):
    context = MigrationContext.configure(
        conn,
        opts={
            "compare_type": True,
            "compare_server_default": True,
            "include_schemas": True,
            "include_name": lambda name, kind, _: kind != "schema" or name == SCHEMA,
            "include_object": lambda o, n, kind, r, c: (
                (o if kind == "table" else o.table).schema == SCHEMA
            ),
        },
    )
    return produce_migrations(context, metadata)


def test_no_draft_of_billing_and_nothing_changed(url: str) -> None:
    engine = create_engine(url)
    with engine.connect() as conn:
        before = _held(conn)
        assert len(before[0]) == 346
        script = _script(conn, Base.metadata)
        assert script.upgrade_ops.ops, "there is something Alembic would have drafted"
        with pytest.raises(DraftRefused, match="never drafted"):
            review_draft(conn, Base.metadata, script, None, recorded=())
        script = _script(conn, Base.metadata)
        listed = Path("app/recorded_differences.tsv").read_text().splitlines()
        review_draft(conn, Base.metadata, script, "place", recorded=listed)
        assert script.upgrade_ops.ops == []
        conn.rollback()
        assert _held(conn) == before
    engine.dispose()


def test_every_billing_table_is_described_only() -> None:
    tables = [t for t in Base.metadata.tables.values() if t.schema == SCHEMA]
    assert tables
    drafted = [t.name for t in tables if (r := rules_of(t)) is None or r.drafted]
    assert drafted == []
