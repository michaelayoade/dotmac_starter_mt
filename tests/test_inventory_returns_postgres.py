"""A piece comes back by its serial number. Not run."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from dotmac_inventory import returns_in
from dotmac_inventory.contracts import DocumentKind
from dotmac_inventory.free import free_stock
from dotmac_inventory.models import Item, ReturnCondition, Serial, StockBalance
from dotmac_inventory.returns_in import (
    checked,
    repaired,
    starting_conditions,
    take_back,
    thrown_away,
)
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.commands import tenant_session
from sqlalchemy import select

from tests.test_inventory_commands_postgres import (  # noqa: F401
    _NOW,
    World,
    database,
    world,
)


@pytest.fixture(autouse=True)
def _switched_on(monkeypatch) -> None:
    monkeypatch.setattr(returns_in, "resolve", lambda db, spec, **said: True)


def _ctx(made: World, db):
    made.actor.sign_in(db)
    return made.actor.context(db, _NOW)


def _condition(made: World, db, code: str) -> uuid.UUID:
    starting_conditions(_ctx(made, db))
    return db.scalars(
        select(ReturnCondition.id).where(ReturnCondition.code == code)
    ).one()


def _sent_out(made: World) -> tuple[uuid.UUID, uuid.UUID]:
    """One serial piece received at 40 and handed out. Item and piece."""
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
    _issue(made, found)
    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        piece = db.scalars(select(Serial.id).where(Serial.item_id == found)).one()
    return found, piece


def _issue(made: World, item: uuid.UUID) -> None:
    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        made.document(
            db,
            DocumentKind.ISSUE,
            item,
            "1",
            from_warehouse=made.warehouse,
            serial_numbers="SN-1",
        )


def _back(made: World, piece: uuid.UUID, code: str) -> None:
    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        condition = _condition(made, db, code)
        take_back(
            _ctx(made, db),
            piece,
            {"found": condition, "into": made.warehouse},
        )


@pytest.mark.parametrize(
    ("code", "free", "value"),
    [("good", 1, 40), ("check", 0, 40)],
)
def test_condition_decides_free_stock_and_value(
    world,  # noqa: F811
    code: str,
    free: int,
    value: int,
) -> None:
    made = world()
    item, piece = _sent_out(made)

    _back(made, piece, code)

    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        balance = db.scalars(
            select(StockBalance).where(StockBalance.item_id == item)
        ).one()
        assert balance.quantity_on_hand == 1
        assert balance.total_value == value
        assert free_stock(db, made.actor.tenant_id, item, made.warehouse) == free


def test_a_held_piece_is_not_handed_out_until_checked(world) -> None:  # noqa: F811
    made = world()
    item, piece = _sent_out(made)
    _back(made, piece, "check")

    with pytest.raises(ConflictError):
        _issue(made, item)
    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        good = _condition(made, db, "good")
        checked(_ctx(made, db), piece, {"found": good})
    _issue(made, item)


def test_a_piece_comes_back_only_while_it_is_out(world) -> None:  # noqa: F811
    made = world()
    _item, piece = _sent_out(made)
    _back(made, piece, "good")

    with pytest.raises(ConflictError):
        _back(made, piece, "good")


def test_taking_back_is_off_until_switched_on(
    world,  # noqa: F811
    monkeypatch,
) -> None:
    monkeypatch.setattr(returns_in, "resolve", lambda db, spec, **said: False)
    _, piece = _sent_out(world)

    with pytest.raises(ConflictError, match="switched off"):
        _back(world, piece, "good")


def test_a_broken_piece_stays_outside_stock_until_repaired(
    world,  # noqa: F811
) -> None:
    made = world()
    item, piece = _sent_out(made)

    _back(made, piece, "broken")

    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        held = db.get(Serial, piece)
        assert (held.status, held.warehouse_id) == ("broken", made.warehouse)
        balance = db.scalars(
            select(StockBalance).where(StockBalance.item_id == item)
        ).one()
        assert (balance.quantity_on_hand, balance.total_value) == (0, 0)
    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        good = _condition(made, db, "good")
        repaired(_ctx(made, db), piece, {"found": good, "into": made.warehouse})
    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        balance = db.scalars(
            select(StockBalance).where(StockBalance.item_id == item)
        ).one()
        assert (balance.quantity_on_hand, balance.total_value) == (1, 40)


def test_a_broken_piece_thrown_away_is_gone_for_good(world) -> None:  # noqa: F811
    made = world()
    _item, piece = _sent_out(made)
    _back(made, piece, "broken")

    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        thrown_away(_ctx(made, db), piece, {})

    with tenant_session(made.actor.engine, made.actor.tenant_id) as db:
        assert db.get(Serial, piece).status == "scrapped"
