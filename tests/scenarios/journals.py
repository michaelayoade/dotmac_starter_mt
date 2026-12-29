"""A journal an accountant writes and posts and the head of finance approves."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from dotmac_accounting.models import JournalEntry

from tests.scenarios.books import ACCOUNTANT, HEAD
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast


def booked(
    cast: Cast,
    held: Held,
    key: str,
    name: str,
    day: date,
    pairs: tuple[tuple[str, str, str], ...],
    *,
    currency: str = "NGN",
    reference: str = "",
    old_number: str = "",
) -> None:
    """Each pair is debit account, credit account, amount."""
    lines = []
    for debit, credit, amount in pairs:
        lines.append({"account_id": debit, "debit": amount, "credit": ""})
        lines.append({"account_id": credit, "debit": "", "credit": amount})
    with cast.acting(*ACCOUNTANT) as ctx:
        make(
            ctx,
            held,
            f"{key}:make",
            name,
            "journal",
            given={
                "posting_date": day.isoformat(),
                "description": name,
                "currency_code": currency,
                **({"reference": reference} if reference else {}),
                **({"old_number": old_number} if old_number else {}),
            },
            lines={"journal_line": lines},
        )
        act(ctx, held, f"{key}:send", name, "journal", "send_in")
    for who, step in ((HEAD, "approve"), (ACCOUNTANT, "post")):
        with cast.acting(*who) as ctx:
            carry_out(
                ctx, JournalEntry, step, UUID(held.ids[name]), key=f"{key}:{step}"
            )
