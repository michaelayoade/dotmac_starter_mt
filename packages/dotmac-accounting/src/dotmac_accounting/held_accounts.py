"""Ledger accounts somebody books on by name, outside the accounts' own page.

Each module that keeps such a reference says so: a ``Partner`` whose target is
``(db, tenant_id) -> {account id or chart code: (who holds it, still running)}``. A move
is refused for any holder, retiring for a running one.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting.models import (
    Account,
    JournalEntry,
    JournalLine,
    JournalRepeat,
)

HELD_ACCOUNTS: Final = "accounting.held_accounts"


def _repeating(db: Session, tenant_id: UUID) -> dict[str, tuple[str, bool]]:
    rows = db.execute(
        select(JournalLine.account_id, JournalRepeat.title)
        .join(
            JournalEntry,
            (JournalEntry.tenant_id == JournalLine.tenant_id)
            & (JournalEntry.id == JournalLine.journal_id),
        )
        .join(
            JournalRepeat,
            (JournalRepeat.tenant_id == JournalEntry.tenant_id)
            & (JournalRepeat.journal_id == JournalEntry.id),
        )
        .where(
            JournalLine.tenant_id == tenant_id,
            JournalRepeat.stopped.is_(False),
        )
    )
    return {
        str(account_id): (f"the repeating entry {title}", True)
        for account_id, title in rows
    }


def held_accounts(db: Session, tenant_id: UUID) -> dict[str, tuple[str, bool]]:
    # not caught: where who holds what can't be read, nothing moves
    found: Any = active_contributions(HELD_ACCOUNTS)
    out = _repeating(db, tenant_id)
    for entry in found:
        for ref, held in entry.target(db, tenant_id).items():
            # a running holder is not hidden by one that has ended
            if held[1] or str(ref) not in out:
                out[str(ref)] = held
    return _by_id(db, tenant_id, out)


def _is_id(ref: str) -> bool:
    try:
        UUID(ref)
    except ValueError:
        return False
    return True


def _by_id(
    db: Session, tenant_id: UUID, held: dict[str, tuple[str, bool]]
) -> dict[str, tuple[str, bool]]:
    """A holder that names an account by its code holds that account."""
    codes = [ref for ref in held if not _is_id(ref)]
    if not codes:
        return held
    out = dict(held)
    rows = db.execute(
        select(Account.id, Account.code).where(
            Account.tenant_id == tenant_id, Account.code.in_(codes)
        )
    )
    for account_id, code in rows:
        if held[code][1] or str(account_id) not in out:
            out[str(account_id)] = held[code]
    return out


def refusal(who: str) -> str:
    return f"{who[:1].upper()}{who[1:]} books on this account: give it another first."


__all__ = ["HELD_ACCOUNTS", "held_accounts", "refusal"]
