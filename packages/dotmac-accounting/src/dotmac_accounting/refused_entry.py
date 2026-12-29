"""A refused booking's entry, kept whole so that it can be booked again.

Everything the entry says is kept, what a line was for included: booking it
later must give the same entry, under the same identity."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.booking import Entry, Line, worded
from sqlalchemy.orm import Session


def kept_form(entry: Entry, total: int | None = None) -> dict[str, Any]:
    """``total``: the sender's number, where the entry is another app's total."""
    return {
        "day": entry.day.isoformat(),
        "currency": entry.currency,
        "rate": None if entry.rate is None else str(entry.rate),
        "may_post_later": entry.may_post_later,
        "takes_back_opening": entry.takes_back_opening,
        "undoes": None if entry.undoes is None else [str(i) for i in entry.undoes],
        "total": total,
        "lines": [
            {
                "account_id": None if x.account_id is None else str(x.account_id),
                "debit": str(x.debit),
                "credit": str(x.credit),
                "dimensions": [[str(a), str(b)] for a, b in x.dimensions],
                "role": x.role,
                "keys": [list(pair) for pair in x.keys],
                "settles": None if x.settles is None else [str(i) for i in x.settles],
                "records": [[kind, str(one)] for kind, one in x.records],
                # only where it is said: an older row says the same without it
                **({"as_settled": True} if x.as_settled else {}),
            }
            for x in entry.lines
        ],
    }


def entry_from(kept: dict[str, Any]) -> Entry:
    lines = tuple(
        Line(
            None if x["account_id"] is None else UUID(x["account_id"]),
            debit=Decimal(x["debit"]),
            credit=Decimal(x["credit"]),
            dimensions=tuple((UUID(a), UUID(b)) for a, b in x["dimensions"]),
            role=x["role"],
            keys=tuple((a, b) for a, b in x["keys"]),
            settles=None
            if x["settles"] is None
            else (x["settles"][0], x["settles"][1], UUID(x["settles"][2])),
            records=tuple((kind, UUID(one)) for kind, one in x["records"]),
            as_settled=x.get("as_settled", False),
        )
        for x in kept["lines"]
    )
    gone = kept.get("undoes")
    return Entry(
        date.fromisoformat(kept["day"]),
        kept["currency"],
        lines,
        None if kept["rate"] is None else Decimal(kept["rate"]),
        may_post_later=kept["may_post_later"],
        takes_back_opening=kept["takes_back_opening"],
        undoes=None if gone is None else (gone[0], gone[1], UUID(gone[2])),
    )


def as_now(db: Session, row: Any) -> Entry:
    """A refused booking's entry as its owner words it today (D-1465). ``row``:
    a `RefusedBooking` with its content kept."""
    return worded(db, row.tenant_id, row.owner, entry_from(row.entry))
