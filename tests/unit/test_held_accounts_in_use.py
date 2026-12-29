"""What no longer is in use holds no ledger account; an item with stock left
still does (K3, H2). Made-up rows: only the columns the database asks for."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

from dotmac_assets import held_accounts as assets_held
from dotmac_assets.models import Asset, AssetBook, AssetCategory, AssetDisposal
from dotmac_inventory import held_accounts as inventory_held
from dotmac_inventory.models import (
    Item,
    ItemCategory,
    StockBalance,
    StockPostingAccounts,
)
from dotmac_kernel.models import Base, Tenant
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


def _session(schema: str, *models) -> Session:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {schema: None}},
    )
    Base.metadata.create_all(
        engine, tables=[Tenant.__table__, *(m.__table__ for m in models)]
    )
    return Session(engine)


def _row(db: Session, model, **given):
    """A row with every required column filled, whatever it means."""
    by_type = {
        str: "x",
        int: 1,
        Decimal: Decimal(0),
        bool: True,
        date: date(2026, 1, 1),
        datetime: datetime(2026, 1, 1, tzinfo=UTC),
    }
    for column in model.__table__.columns:
        if column.name in given or column.nullable or column.default is not None:
            continue
        if column.server_default is not None:
            continue
        kind = column.type.python_type
        given[column.name] = by_type[kind] if kind in by_type else uuid4()
    table = model.__table__
    db.execute(table.insert().values(**given))
    return given


def test_k3_an_inactive_item_with_stock_left_still_holds_its_account() -> None:
    db = _session(
        "mod_inventory", Item, ItemCategory, StockBalance, StockPostingAccounts
    )
    tenant, item, account = uuid4(), uuid4(), str(uuid4())
    _row(
        db,
        Item,
        id=item,
        tenant_id=tenant,
        sku="S1",
        name="Cable",
        currency_code="NGN",
        is_active=False,
        stock_account=account,
    )
    assert inventory_held.held(db, tenant)[account] == ("the item Cable", False)

    _row(
        db,
        StockBalance,
        tenant_id=tenant,
        item_id=item,
        quantity_on_hand=Decimal(3),
        quantity_reserved=Decimal(0),
        total_value=Decimal(0),
        current_unit_cost=Decimal(0),
    )
    assert inventory_held.held(db, tenant)[account] == ("the item Cable", True)


def test_h2_a_disposed_asset_holds_no_account(monkeypatch) -> None:
    monkeypatch.setattr(assets_held, "resolve", lambda *a, **k: "")
    db = _session("mod_assets", Asset, AssetBook, AssetCategory, AssetDisposal)
    tenant = uuid4()
    accounts = {}
    for code, state in (("A-1", "disposed"), ("A-2", "in_use")):
        asset, account = uuid4(), uuid4()
        _row(
            db,
            Asset,
            id=asset,
            tenant_id=tenant,
            code=code,
            name=code,
            state=state,
        )
        _row(
            db,
            AssetBook,
            tenant_id=tenant,
            asset_id=asset,
            status="active",
            months=12,
            months_taken=0,
            cost=Decimal(0),
            residual_value=Decimal(0),
            written_off=Decimal(0),
            asset_account_id=account,
        )
        accounts[code] = str(account)

    found = assets_held.held(db, tenant)

    assert accounts["A-1"] not in found
    assert found[accounts["A-2"]] == ("the asset A-2", True)


def test_a_group_s_account_is_held_and_named_by_the_group() -> None:
    db = _session(
        "mod_inventory", Item, ItemCategory, StockBalance, StockPostingAccounts
    )
    tenant, account = uuid4(), uuid4()
    _row(
        db,
        ItemCategory,
        tenant_id=tenant,
        code="C",
        name="Cables",
        cost_account=account,
    )
    assert inventory_held.held(db, tenant)[str(account)] == (
        "the item group Cables",
        True,
    )
