"""Journals posted over ticked rows: one save each, each with its own refusal.

The press on a row is the journal's own declared "post", so it takes every rule
of posting one. A journal that credits a cash account pays money out and is
posted on its record only, as everything that pays out is.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any
from uuid import UUID

from dotmac_kernel.action_preview import Worked, confirm_worked
from dotmac_kernel.commands import ALREADY_DONE, DONE, Key
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.list_action import PAYS_OUT
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_accounting.contracts import JournalStatus
from dotmac_accounting.models import Account, JournalEntry, JournalLine

_WAITS = (JournalStatus.DRAFT, JournalStatus.APPROVED)
_POST = LocalizedText("accounting.post_many", "Post")
_NOT_NOW = LocalizedText("accounting.post_many_not_now", "This journal can't be posted")


def _journal(ctx: ListContext, record_id: UUID) -> Any:
    journal = ctx.db.get(JournalEntry, record_id)
    if journal is None or journal.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_NOW)
    if journal.status not in _WAITS:
        raise ActionRefused(_NOT_NOW)
    pays = ctx.db.scalar(
        select(JournalLine.id)
        .join(Account, Account.id == JournalLine.account_id)
        .where(
            JournalLine.tenant_id == ctx.tenant_id,
            JournalLine.journal_id == journal.id,
            JournalLine.credit > 0,
            Account.is_cash.is_(True),
        )
        .limit(1)
    )
    if pays is not None:
        raise ActionRefused(PAYS_OUT)
    return journal


def _works(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    journal = _journal(ctx, UUID(str(record_id)))
    return Worked(
        columns=("Journal", journal.currency_code),
        rows=((journal.number, f"{journal.total_debit:,.2f}"),),
        totals=((f"Posted {journal.currency_code}", journal.total_debit),),
    )


def _post(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _journal(ctx, record_id)
    confirm_worked()
    try:
        answer = carry_out(
            ctx,
            JournalEntry,
            "post",
            record_id,
            key=Key("form", f"post_many:{ctx.key}"),
        )
    except DomainError as error:
        raise ActionRefused(str(error)) from None
    if answer.outcome not in (DONE, ALREADY_DONE):
        raise ActionRefused(_NOT_NOW)


_made = action(
    "post_many",
    _POST,
    "accounting.journal.post",
    _post,
    confirm=LocalizedText("accounting.post_many.confirm", "Post these journals?"),
    applies_to=lambda row: str(row.get("status")) in {s.value for s in _WAITS},
    unavailable=_NOT_NOW,
    refusals=(_NOT_NOW, PAYS_OUT),
    bulk="each",
    works_out=_works,
)
#: Over ticked rows only: one record has its own "Post".
POST_MANY = replace(_made, spec={**_made.spec, "row": False})

__all__ = ["POST_MANY"]
