"""Stock on a day, from the movements. Not run."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

from dotmac_inventory.reports import _OnDay


class _Db:
    def __init__(self, rows):
        self.rows, self.said = rows, None

    def execute(self, query):
        self.said = str(query)
        return SimpleNamespace(all=lambda: self.rows)


def _query(**filters):
    return SimpleNamespace(
        filters=filters, moment=datetime(2026, 12, 27, tzinfo=UTC), after=None, limit=10
    )


def test_each_lot_keeps_its_own_quantity_and_value() -> None:
    db = _Db(
        [
            ("A", "Router", "Store", "L1", Decimal(2), Decimal(20)),
            ("A", "Router", "Store", "L2", Decimal(5), Decimal(500)),
            ("B", "Cable", "Store", None, Decimal(0), Decimal(0)),
        ]
    )

    page = _OnDay().page(db, SimpleNamespace(tenant_id=uuid.uuid4()), _query())

    assert [(x["lot"], x["quantity"], x["value"]) for x in page.rows] == [
        ("L1", 2, 20),
        ("L2", 5, 500),
    ]
    assert "lot_id" in db.said and "GROUP BY" in db.said


def test_a_day_reads_only_what_happened_by_its_end() -> None:
    db = _Db([])

    _OnDay().page(db, SimpleNamespace(tenant_id=uuid.uuid4()), _query(day="2026-11-30"))

    assert "occurred_at <" in db.said
