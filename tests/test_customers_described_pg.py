"""Customers' three existing tables: the models say what the database says."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from dotmac_customers.models import TENANT_TABLES, metadata_table
from dotmac_kernel.doctype import rules_of
from dotmac_kernel.migrations.difference import differences
from sqlalchemy import create_engine

from alembic import command
from alembic.config import Config
from tests.owner_scratch import owner_scratch_database

_LOCATIONS = (
    "packages/dotmac-kernel/src/dotmac_kernel/migrations/versions",
    "alembic/versions",
    "packages/dotmac-customers/src/dotmac_customers/migrations/versions",
)


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    with owner_scratch_database("described") as scratch:
        old = os.environ.get("MIGRATION_DATABASE_URL")
        os.environ["MIGRATION_DATABASE_URL"] = scratch
        try:
            config = Config("alembic.ini")
            config.set_main_option("version_locations", " ".join(_LOCATIONS))
            command.upgrade(config, "heads")
            yield scratch
        finally:
            if old is None:
                del os.environ["MIGRATION_DATABASE_URL"]
            else:
                os.environ["MIGRATION_DATABASE_URL"] = old


def test_no_difference_at_all(url: str) -> None:
    tables = [metadata_table(name) for name in TENANT_TABLES]
    engine = create_engine(url)
    with engine.connect() as conn:
        lines = differences(conn, tables, whole_schema="mod_customers")
    engine.dispose()
    assert [str(line) for line in lines] == []


def test_they_are_described_and_never_drafted() -> None:
    for name in TENANT_TABLES:
        rules = rules_of(metadata_table(name))
        assert rules is not None and not rules.drafted
