"""Accounts only the modules book on: what is owed to and by us, and tax.

They are the accounts the posting rules give those roles. A journal made by
hand takes none of them, unless the setting allows it and a reason is said.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from uuid import UUID

from dotmac_kernel.booking import LedgerRefusal, bound_ledger
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from sqlalchemy.orm import Session

from dotmac_accounting.posting_settings import HAND_ON_MODULE_ACCOUNTS, rules_spec

_WORDS = ("receivable", "payable", "tax")


def _ids(entry: Any) -> Iterable[str]:
    if isinstance(entry, str):
        yield entry
    elif isinstance(entry, dict):
        for value in entry.values():
            yield from _ids(value)


def module_accounts(db: Session, tenant_id: UUID) -> frozenset[UUID]:
    try:
        catalogues = getattr(bound_ledger(), "catalogues", None)
    except LedgerRefusal:
        return frozenset()
    if catalogues is None:
        return frozenset()
    found: set[UUID] = set()
    scope = SettingScope.tenant(tenant_id)
    for owner in catalogues.owners():
        roles = catalogues.get(owner).roles
        rules = resolve_strict(db, rules_spec(owner), scope=scope) or {}
        for role, entry in rules.items():
            spec = roles.get(role)
            if spec is None:
                continue
            if spec.tax_phase or any(word in role for word in _WORDS):
                found.update(UUID(one) for one in _ids(entry))
    return frozenset(found)


def hand_refusal(
    db: Session, tenant_id: UUID, accounts: Iterable[UUID], reason: str | None
) -> str | None:
    """Why a journal made by hand may not book on these accounts, or None."""
    if not module_accounts(db, tenant_id).intersection(accounts):
        return None
    allowed = resolve_strict(
        db, HAND_ON_MODULE_ACCOUNTS, scope=SettingScope.tenant(tenant_id)
    )
    if not allowed:
        return (
            "A module keeps this account (owed to or by us, or tax): it takes no "
            "entry by hand."
        )
    if not (reason or "").strip():
        return "Say in the reference why this account is booked by hand."
    return None


__all__ = ["hand_refusal", "module_accounts"]
