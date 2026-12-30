"""`dotmac-app-key` never deletes from the integration's sealed tables: each
store deletes its own rows, all of them or only those under lost keys."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from dotmac_integration import held_calls, sealed_inputs, sealed_store
from dotmac_integration.models import SCHEMA

STORES = [
    (sealed_store._Store(), sealed_store.ConnectorSecret),
    (sealed_inputs._Store(), sealed_inputs.ProvisionStepSecret),
    (held_calls._Store(), held_calls.HeldCall),
]


def _value(column: sa.Column[Any], under: str) -> Any:
    if column.name == "sealed_value":
        return f"sealed:v1:{under}:x"
    if isinstance(column.type, sa.Uuid):
        return uuid.uuid4()
    if isinstance(column.type, sa.DateTime):
        return datetime.now(UTC)
    if isinstance(column.type, sa.Integer):
        return 1
    if isinstance(column.type, sa.JSON):
        return {}
    return uuid.uuid4().hex[:8]


@pytest.mark.parametrize(("store", "model"), STORES, ids=lambda s: type(s).__name__)
@pytest.mark.parametrize(
    ("key_ids", "left"),
    [(None, []), (["lost"], ["kept"]), ([], ["kept", "lost"])],
    ids=["every row", "lost keys", "no key"],
)
def test_a_store_discards_its_own_rows(
    store: Any, model: Any, key_ids: list[str] | None, left: list[str]
) -> None:
    table = model.__table__
    engine = sa.create_engine("sqlite://").execution_options(
        schema_translate_map={SCHEMA: None}
    )
    with engine.connect() as connection:
        connection.execute(
            sa.schema.CreateTable(table, include_foreign_key_constraints=[])
        )
        for under in ("kept", "lost"):
            connection.execute(
                table.insert().values(
                    {
                        c.name: _value(c, under)
                        for c in table.columns
                        if c.name == "sealed_value"
                        or (not c.nullable and c.default is None)
                    }
                )
            )

        removed = store.discard(connection, key_ids)

        found = connection.scalars(sa.select(table.c.sealed_value)).all()
    assert removed == 2 - len(left)
    assert sorted(v.split(":")[2] for v in found) == left


def test_a_table_that_was_never_migrated_has_nothing_to_discard() -> None:
    engine = sa.create_engine("sqlite://").execution_options(
        schema_translate_map={SCHEMA: None}
    )
    with engine.connect() as connection:
        assert [store.discard(connection, None) for store, _ in STORES] == [0, 0, 0]
