"""The stock list another application reads, and the copy it keeps. Not run."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

from dotmac_inventory import stock_share
from dotmac_inventory.contracts import DocumentKind
from dotmac_inventory.manifest import module
from dotmac_inventory.models import (
    Item,
    OtherStock,
    OtherStockRow,
    StockShare,
    Warehouse,
)
from dotmac_inventory.other_stock import mark_last_known, take
from dotmac_kernel.testing.commands import tenant_session
from sqlalchemy import select, text

from tests.test_inventory_commands_postgres import (  # noqa: F401
    _NOW,
    World,
    database,
    world,
)


def _refresh(made: World, now=_NOW) -> int:
    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        made.actor.sign_in(db)
        return stock_share.refresh(db, made.actor.tenant_id, now)


def _rows(made: World, kind: str) -> list[StockShare]:
    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        rows = list(db.scalars(select(StockShare).where(StockShare.kind == kind)))
        db.expunge_all()
    return rows


def _serial_piece(made: World) -> uuid.UUID:
    """One serial piece received into the shared store."""
    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        item = Item(
            tenant_id=made.actor.tenant_id,
            sku="ONT",
            name="ONT",
            base_uom="each",
            currency_code="NGN",
            track_serials=True,
        )
        db.add(item)
        db.flush()
        found = item.id
        made.document(
            db,
            DocumentKind.RECEIPT,
            found,
            "1",
            to_warehouse=made.warehouse,
            unit_cost=Decimal(40),
            currency_code="NGN",
            serial_numbers="SN-1",
        )
    return found


def _change_store(made: World, **values) -> None:
    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        made.actor.sign_in(db)
        store = db.get(Warehouse, made.warehouse)
        for name, value in values.items():
            setattr(store, name, value)


def test_free_quantity_of_a_shared_place(world) -> None:  # noqa: F811
    made = world()
    made.reserve(quantity="4")

    _refresh(made)

    levels = {(row.sku, row.place_code): row.quantity for row in _rows(made, "level")}
    assert levels[("PLAIN", "A")] == 6
    assert {row.sku for row in _rows(made, "item")} == {"PLAIN", "SECOND", "LOTTED"}


def test_a_place_somebody_holds_is_not_sent(world) -> None:  # noqa: F811
    made = world()
    _change_store(made, holder_installer=uuid.uuid4())

    _refresh(made)

    assert _rows(made, "level") == []
    assert all(row.place_name is None for row in _rows(made, "item"))


def test_a_place_that_stops_qualifying_empties_and_stays(world) -> None:  # noqa: F811
    made = world()
    _refresh(made)
    ids = {row.id for row in _rows(made, "level")}

    _change_store(made, allows_issues=False)
    _refresh(made)

    levels = _rows(made, "level")
    assert {row.id for row in levels} == ids
    assert {(row.active, row.quantity, row.place_code) for row in levels} == {
        (False, None, None)
    }


def test_a_used_serial_goes_on_without_its_place(world) -> None:  # noqa: F811
    made = world()
    item = _serial_piece(made)
    _refresh(made)
    assert [(row.free, row.place_code) for row in _rows(made, "serial")] == [
        (True, "A")
    ]

    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        made.document(
            db,
            DocumentKind.ISSUE,
            item,
            "1",
            from_warehouse=made.warehouse,
            serial_numbers="SN-1",
        )
    _refresh(made)

    assert [
        (row.serial_number, row.free, row.place_code, row.place_name)
        for row in _rows(made, "serial")
    ] == [("SN-1", False, None, None)]


def test_an_unchanged_row_keeps_its_version(world) -> None:  # noqa: F811
    made = world()
    _refresh(made)
    before = {row.id: row.version for row in _rows(made, "item")}
    (as_at,) = _rows(made, "as_at")

    assert _refresh(made, _NOW.replace(year=_NOW.year + 1)) == 0

    assert {row.id: row.version for row in _rows(made, "item")} == before
    (later,) = _rows(made, "as_at")
    assert later.version > as_at.version


def _record(made: World, installation: uuid.UUID, **sent):
    row = {
        "kind": "level",
        "sku": "PLAIN",
        "name": "Plain",
        "unit": "each",
        "category": None,
        "stocked": True,
        "serial_tracked": False,
        "place_code": "A",
        "place_name": "Store",
        "quantity": "6",
        "serial_number": None,
        "free": None,
        "active": True,
        "as_at": None,
        **sent,
    }
    return SimpleNamespace(
        tenant_id=made.actor.tenant_id,
        installation_id=installation,
        payload={"source_application": "fin", "id": "r1", "record": row},
    )


def _taken(made: World, record) -> list[OtherStock]:
    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        take(db, record)
        rows = list(db.scalars(select(OtherStock)))
        db.expunge_all()
    return rows


def test_a_row_is_saved_once_and_follows_the_sender(world) -> None:  # noqa: F811
    made = world()
    one = uuid.uuid4()
    _taken(made, _record(made, one))
    _taken(made, _record(made, one))

    (row,) = _taken(made, _record(made, one, quantity=None, active=False))

    assert (row.what, row.quantity, row.active) == (OtherStockRow.LEVEL, None, False)


def test_two_connections_do_not_share_rows(world) -> None:  # noqa: F811
    made = world()
    _taken(made, _record(made, uuid.uuid4()))

    assert len(_taken(made, _record(made, uuid.uuid4()))) == 2


def test_stock_of_a_connection_no_longer_on_is_last_known(world) -> None:  # noqa: F811
    made = world()
    one = uuid.uuid4()
    _taken(made, _record(made, one))

    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        assert mark_last_known(db, made.actor.tenant_id, set()) == 1
        (row,) = db.scalars(select(OtherStock))
        assert row.last_known_on == row.read_at.date()
        assert mark_last_known(db, made.actor.tenant_id, {one}) == 1
        assert row.last_known_on is None


def test_every_inventory_table_is_under_row_security(world) -> None:  # noqa: F811
    """What the database says, for the tables of every step (D-736)."""
    made = world()
    with made.admin.connect() as connection:
        found = connection.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,"
                " (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid),"
                " has_table_privilege('app_user', c.oid, 'SELECT')"
                " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'mod_inventory' AND c.relkind = 'r'"
            )
        ).all()

    assert {name for name, *_ in found} == set(module.tables)
    assert [row for row in found if not (row[1] and row[2] and row[3] and row[4])] == []
