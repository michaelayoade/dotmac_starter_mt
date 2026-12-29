"""Kernel `0064`: Region, the company's own named areas and their tree."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from types import SimpleNamespace

import psycopg
import pytest
from alembic.config import Config
from dotmac_kernel.migrations.difference import differences
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from alembic import command
from tests.owner_scratch import owner_scratch_database


@pytest.fixture(scope="module")
def engine() -> Iterator[Engine]:
    with owner_scratch_database("regions") as scratch:
        old = os.environ.get("MIGRATION_DATABASE_URL")
        os.environ["MIGRATION_DATABASE_URL"] = scratch
        try:
            command.upgrade(Config("alembic.ini"), "heads")
            made = create_engine(scratch)
            yield made
            made.dispose()
        finally:
            if old is None:
                del os.environ["MIGRATION_DATABASE_URL"]
            else:
                os.environ["MIGRATION_DATABASE_URL"] = old


def _tenant(conn) -> uuid.UUID:
    key = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO public.tenants (id, slug, name, is_active) "
            "VALUES (:i, :s, 'T', true)"
        ),
        {"i": key, "s": key.hex},
    )
    return key


def _region(conn, tenant, code, name, parent=None, active=True) -> uuid.UUID:
    key = uuid.uuid4()
    # past the history guard: these are about what the database itself holds
    conn.connection.dbapi_connection.execute(
        "INSERT INTO public.regions (id, tenant_id, name, code, parent, position, "
        "active) VALUES (%s, %s, %s, %s, %s, 0, %s)",
        (key, tenant, name, code, parent, active),
    )
    return key


def test_the_database_says_what_the_class_says(engine: Engine) -> None:
    from dotmac_kernel.regions import Region

    with engine.connect() as conn:
        assert differences(conn, [Region.__table__]) == []


def test_a_region_is_never_part_of_itself(engine: Engine) -> None:
    with engine.begin() as conn:
        tenant = _tenant(conn)
        north = _region(conn, tenant, "N", "North")
        kano = _region(conn, tenant, "KN", "Kano", north)
    with pytest.raises(psycopg.Error, match="circle"), engine.begin() as conn:
        conn.connection.dbapi_connection.execute(
            "UPDATE public.regions SET parent = %s WHERE id = %s", (kano, north)
        )


def test_two_regions_in_use_never_share_a_name(engine: Engine) -> None:
    with engine.begin() as conn:
        tenant = _tenant(conn)
        _region(conn, tenant, "A", "Coast")
        _region(conn, tenant, "B", "coast", active=False)  # one out of use may
    with (
        pytest.raises((psycopg.Error, IntegrityError), match="uq_regions"),
        engine.begin() as conn,
    ):
        _region(conn, tenant, "C", "COAST")


def test_joining_moves_what_is_part_of_a_region_and_retires_it(engine: Engine) -> None:
    from dotmac_kernel.places_web import join_region, would_move
    from dotmac_kernel.regions import Region

    with engine.begin() as conn:
        tenant = _tenant(conn)
        old = _region(conn, tenant, "O", "Old")
        new = _region(conn, tenant, "N", "New")
        part = _region(conn, tenant, "P", "Part", old)
    with Session(engine) as db:
        ctx = SimpleNamespace(db=db, tenant_id=tenant)
        shown = would_move(ctx, str(old), {})
        assert shown.rows == (("Regions that are part of it", "1"),)
        join_region(ctx, str(old), {"into": str(new)})
        db.commit()
        assert db.get(Region, part).parent == new
        assert db.get(Region, old).active is False
