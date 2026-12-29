"""What the ledger booked is not listed as still to be sent (D-500).

This reads the query only; that the ledger writes the mark needs a database case.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from dotmac_billing.money_commands import kept_orders
from sqlalchemy import select
from sqlalchemy.dialects import postgresql


class _Db:
    said: Any = None

    def scalars(self, statement: Any) -> list[Any]:
        self.said = statement.compile(dialect=postgresql.dialect())
        return []


def test_billings_list_leaves_out_what_is_marked_booked_here() -> None:
    db = _Db()

    assert kept_orders(db, uuid4(), select(uuid4())) == []  # type: ignore[arg-type]

    assert "posting_group_id NOT IN" in str(db.said)
    assert "here" in db.said.params.values()
