"""Billing's two questions to whoever keeps the tax register.

A journal line that chooses an account by tax names the tax by its word, so that
a rule set by that word answers (D-692) and an application that takes billing's
daily totals in knows it (D-606). Billing keeps the ids everywhere else: only the
entry handed to the books is worded. And the VAT of the days totalled goes with
the totals. Nothing here imports the tax module.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.booking import Entry
from dotmac_kernel.contributions import (
    ContributionError,
    NothingInstalled,
    partner,
    switched_off_keys,
)
from dotmac_posting_contracts import TAX_CODE_ID
from sqlalchemy.orm import Session

VAT_FACTS_POINT: Final = "billing.vat_facts"


def facts() -> Any:
    """``None`` where nobody keeps a tax register here."""
    try:
        return partner(VAT_FACTS_POINT)
    except (ContributionError, NothingInstalled):
        return None


def switched_off() -> bool:
    """The register's module is here and switched off: what a day's VAT was
    can't be asked until it is back. One that was never on keeps none."""
    return bool(switched_off_keys(VAT_FACTS_POINT))


def words(db: Session, tenant_id: UUID, ids: Iterable[str]) -> dict[str, str]:
    found = facts()
    return {} if found is None else found.code_words(db, tenant_id, tuple(ids))


def named_taxes(db: Session, tenant_id: UUID, entry: Entry | None) -> Entry | None:
    """The entry with each tax named by its word."""
    if entry is None:
        return None
    ids = {
        value
        for line in entry.lines
        for name, value in line.keys
        if name == TAX_CODE_ID
    }
    if not ids:
        return entry
    said = words(db, tenant_id, ids)
    return replace(
        entry,
        lines=tuple(
            replace(
                line,
                keys=tuple(
                    (name, said.get(value, value) if name == TAX_CODE_ID else value)
                    for name, value in line.keys
                ),
            )
            for line in entry.lines
        ),
    )


__all__ = ["VAT_FACTS_POINT", "facts", "named_taxes", "switched_off", "words"]
