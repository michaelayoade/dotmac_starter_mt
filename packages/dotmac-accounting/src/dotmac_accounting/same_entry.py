"""An entry of a file that stands in these books already (D-2475).

A file knows a journal by its old number. One made here without an old number is
found by what it says: its day, its currency, and its accounts with their amounts.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Final
from uuid import UUID

from dotmac_kernel.doctype_resource import FileRefusal
from dotmac_kernel.record_kind import ActionField
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting.contracts import JournalStatus
from dotmac_accounting.models import JournalEntry, JournalLine

#: The file's own column, and the field of the journal that keeps the answer.
ANOTHER_ENTRY: Final = "another_entry"
ANOTHER_ENTRY_ASK: Final = ActionField(
    ANOTHER_ENTRY,
    LocalizedText("accounting.field.another_entry", "Why it is another entry"),
)
#: Not in the books any more: it holds nothing.
ENDED: Final = (JournalStatus.VOID, JournalStatus.REVERSED)

#: (account, debit, credit)
SaidLine = tuple[UUID, Decimal, Decimal]


def entry_here(
    db: Session,
    tenant_id: UUID,
    *,
    day: date,
    currency: str,
    lines: Sequence[SaidLine],
) -> str | None:
    """The number of a journal here that says the same; None: none does. A draft
    counts, for it is booked later, and so does one a module made. What was taken
    back doesn't, nor what took it back: the two are nought together."""
    entry, line = JournalEntry, JournalLine
    held: dict[UUID, tuple[str, list[SaidLine]]] = {}
    for found in db.execute(
        select(entry.id, entry.number, line.account_id, line.debit, line.credit)
        .join(line, (line.tenant_id == entry.tenant_id) & (line.journal_id == entry.id))
        .where(
            entry.tenant_id == tenant_id,
            # the four that ix_journal_entries_said is made for (ac_0033)
            entry.old_number.is_(None),
            entry.posting_date == day,
            entry.total_debit == sum((debit for _, debit, _ in lines), Decimal(0)),
            entry.currency_code == currency,
            entry.status.not_in(ENDED),
            entry.reverses_journal_id.is_(None),
        )
        .order_by(entry.number)
    ):
        _, has = held.setdefault(found.id, (found.number, []))
        has.append((found.account_id, found.debit, found.credit))
    said = sorted(lines)
    return next((number for number, has in held.values() if sorted(has) == said), None)


def held_as(number: str) -> FileRefusal:
    return FileRefusal(
        "same_entry_here",
        f"The same as journal {number}: day, accounts and amounts. If it is another "
        f'one, fill "{ANOTHER_ENTRY_ASK.label.default}".',
        ANOTHER_ENTRY,
    )


__all__ = ["ANOTHER_ENTRY", "ANOTHER_ENTRY_ASK", "ENDED", "entry_here", "held_as"]
