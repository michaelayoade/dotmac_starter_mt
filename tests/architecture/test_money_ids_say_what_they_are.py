"""Every id column of the money modules says what it is: a key the database
holds, a link, or a ``reference`` with its reason. A bare id is refused. Not run
yet."""

from __future__ import annotations

import importlib

import pytest
import sqlalchemy as sa
from dotmac_kernel.doctype import field_of

MODULES = ("billing", "collections", "payments", "money_flows", "subscriptions")


def _said(column: sa.Column) -> bool:
    if column.info.get("file_reference"):
        return True
    said = field_of(column)
    return said is not None and bool(said.link or said.outside or said.reference)


@pytest.mark.parametrize("module", MODULES)
def test_no_id_column_is_bare(module: str) -> None:
    importlib.import_module("dotmac_customers.manifest")
    importlib.import_module(f"dotmac_{module}.manifest")
    models = importlib.import_module(f"dotmac_{module}.models")
    tables = {
        table
        for found in vars(models).values()
        if (table := getattr(found, "__table__", None)) is not None
    }
    bare = sorted(
        f"{table.name}.{column.name}"
        for table in tables
        for column in table.columns
        if column.name not in ("id", "tenant_id")
        and isinstance(column.type, sa.Uuid)
        and not (column.foreign_keys or column.primary_key or _said(column))
    )
    assert bare == []
