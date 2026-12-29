"""Only an item row of the copied stock is marked for field work, and only in
its own company. Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_inventory import other_stock
from dotmac_inventory.models import OtherStockRow

TENANT = uuid4()


class _Db:
    def __init__(self, row):  # type: ignore[no-untyped-def]
        self.row = row

    def get(self, *_, **__):  # type: ignore[no-untyped-def]
        return self.row

    def flush(self) -> None:
        pass


def _row(what, tenant_id=TENANT):  # type: ignore[no-untyped-def]
    return SimpleNamespace(what=what, tenant_id=tenant_id, usable=False)


def test_an_item_row_is_marked_and_unmarked() -> None:
    row = _row(OtherStockRow.ITEM)
    assert other_stock.set_usable(_Db(row), TENANT, uuid4(), True) and row.usable
    assert other_stock.set_usable(_Db(row), TENANT, uuid4(), False)
    assert not row.usable


def test_a_level_a_serial_or_another_companys_row_is_not() -> None:
    for row in (
        _row(OtherStockRow.LEVEL),
        _row(OtherStockRow.SERIAL),
        _row(OtherStockRow.ITEM, uuid4()),
        None,
    ):
        assert not other_stock.set_usable(_Db(row), TENANT, uuid4(), True)
