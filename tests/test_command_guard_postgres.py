"""The five faults of the money guard, each as a case that must be refused.

Uses the made-up tables of the command kit.
"""

from __future__ import annotations

import pytest
from dotmac_kernel import command_guard
from dotmac_kernel.command_guard import UnguardedWriteError
from dotmac_kernel.testing.commands import tenant_session
from sqlalchemy import insert, text
from sqlalchemy.dialects.postgresql import insert as upsert_into
from sqlalchemy.exc import ProgrammingError

from tests.test_command_kit_postgres import (
    MODULE,
    SCHEMA,
    Claim,
    Shelf,
    _key,
    _reaching,
    database,  # noqa: F401 -- the fixture
    world,  # noqa: F401 -- the fixture
)


@pytest.fixture
def born(monkeypatch):
    """A claim is born "held", for this test only."""
    monkeypatch.setattr(command_guard, "_starts", {})
    command_guard.starting_states(Claim, "status", "held")


def _new(tenant_id, part_id, status):
    return {
        "tenant_id": tenant_id,
        "part_id": part_id,
        "ref": "born",
        "quantity": 1,
        "status": status,
        "made_by": "x",
        "made_at": None,
    }


def test_the_guard_offers_no_way_to_call_oneself_a_command() -> None:
    for name in ("running", "hold", "held", "road_open"):
        assert not hasattr(command_guard, name)
        assert name not in command_guard.__all__


def test_a_failed_save_leaves_no_statement_counted_as_checked(world) -> None:
    mine = world()

    def reach(db, shelf):
        try:
            with db.begin_nested():
                db.add(Claim(tenant_id=shelf.tenant_id))  # refused by NOT NULL
                db.flush()
        except Exception:
            pass
        db.execute(text(f"UPDATE {SCHEMA}.kt_shelves SET total = 0"))  # noqa: S608

    with pytest.raises(UnguardedWriteError):
        mine.actor.run(_reaching(reach), mine.ask(), _key())


@pytest.mark.parametrize("road", ["session", "bulk", "core"])
def test_a_record_is_not_born_in_a_later_state(world, born, road) -> None:
    mine = world()
    actor = mine.actor
    values = _new(actor.tenant_id, mine.ask().part_id, "released")
    with tenant_session(actor.engine, actor.tenant_id) as db:
        with pytest.raises(UnguardedWriteError, match="starts with"):
            if road == "session":
                db.add(Claim(**values))
                db.flush()
            elif road == "bulk":
                db.execute(insert(Claim), [values])
            else:
                db.execute(insert(Claim.__table__).values(**values))
        db.rollback()


def test_an_insert_that_would_overwrite_is_a_change(world) -> None:
    mine = world()

    def reach(db, shelf):
        db.execute(
            upsert_into(Shelf)
            .values(
                id=shelf.id,
                tenant_id=shelf.tenant_id,
                part_id=shelf.part_id,
                total=0,
                held=0,
            )
            .on_conflict_do_update(index_elements=["id"], set_={"total": 0})
        )

    with pytest.raises(UnguardedWriteError):
        mine.actor.run(_reaching(reach), mine.ask(), _key())


def test_a_function_the_app_may_run_is_named_by_its_module(world) -> None:
    mine = world()
    with mine.owner.begin() as connection:
        connection.execute(
            text(
                f"CREATE FUNCTION {SCHEMA}.planted() RETURNS void LANGUAGE sql "
                f"AS 'UPDATE {SCHEMA}.kt_shelves SET total = 0'"
            )
        )
        found = command_guard.stray_functions(connection, [MODULE])
        assert f"{SCHEMA}.planted" in found
        for statement in command_guard.function_statements(
            f"{SCHEMA}.planted()", app=False
        ):
            connection.execute(text(statement))
        assert command_guard.stray_functions(connection, [MODULE]) == []
    with tenant_session(mine.actor.engine, mine.actor.tenant_id) as db:
        with pytest.raises(ProgrammingError, match="permission denied"):
            db.execute(text(f"SELECT {SCHEMA}.planted()"))
        db.rollback()
