"""The Words page: every word a module ships, beside the company's own.

Only the kernel's wording contract decides what may be renamed (`validate_words`:
known ids, no empty or over-long text, the same placeholders, no two values of a
list sharing a word). A rename is the one setting row `wording/<module>.words`, so
history, restore, export, permissions and the page lock all apply as everywhere
else. A word is shown, searched and saved by the shipped text and the company's
own, never by its id.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.settings_models import DomainSettingHistory
from dotmac_kernel.wording import (
    WORDING_DOMAIN,
    WordingError,
    WordingRegistry,
    load_words,
    words_key,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_settings_admin import service, workspace

MAX_SHOWN = 200


def word_token(message_id: str) -> str:
    return hashlib.sha256(f"word/{message_id}".encode()).hexdigest()[:12]


@dataclass(slots=True)
class WordRow:
    token: str
    shipped: str
    own: str
    changed: bool
    error: str = ""


@dataclass(slots=True)
class WordsResult:
    saved: bool = False
    proposed: bool = False
    stale: bool = False
    stale_by: str | None = None
    refused: bool = False
    reason_missing: bool = False
    errors: dict[str, str] = field(default_factory=dict)
    #: field name (`w_<token>`) -> message, for the fields a refusal marks
    field_errors: dict[str, str] = field(default_factory=dict)


NAME_WORD = "module_name"


def module_label(registry: WordingRegistry, module: str) -> str:
    """The module's declared name (its ``<module>.module_name`` word)."""
    word_id = f"{module}.{NAME_WORD}"
    return (
        registry.default_word(word_id) if word_id in registry.word_ids(module) else ""
    )


def modules(registry: WordingRegistry | None) -> list[str]:
    """Modules that declare a name and have at least one other word to show."""
    if registry is None:
        return []
    return sorted(
        m
        for m in registry.modules()
        if module_label(registry, m) and len(registry.word_ids(m)) > 1
    )


def version_of(db: Session, tenant_id: UUID, module: str) -> str:
    """A fingerprint of this module's word history, never of any word."""
    row = db.execute(
        select(DomainSettingHistory.id)
        .where(
            DomainSettingHistory.tenant_id == tenant_id,
            DomainSettingHistory.domain == str(WORDING_DOMAIN),
            DomainSettingHistory.key == words_key(module),
        )
        .order_by(
            DomainSettingHistory.changed_at.desc(), DomainSettingHistory.id.desc()
        )
        .limit(1)
    ).first()
    return hashlib.sha256(f"{module}|{row[0] if row else ''}".encode()).hexdigest()[:32]


def rows_of(
    db: Session,
    registry: WordingRegistry,
    tenant_id: UUID,
    module: str,
    query: str = "",
) -> list[WordRow]:
    own = load_words(db, registry, tenant_id, module)
    needle = query.strip().lower()
    out: list[WordRow] = []
    for message_id in sorted(registry.word_ids(module)):
        shipped = registry.default_word(message_id)
        mine = own.get(message_id, "")
        if needle and needle not in shipped.lower() and needle not in mine.lower():
            continue
        out.append(WordRow(word_token(message_id), shipped, mine, message_id in own))
    return out[:MAX_SHOWN]


def search_all(
    db: Session, registry: WordingRegistry, tenant_id: UUID, query: str
) -> list[tuple[str, list[WordRow]]]:
    """Module by module, the words that match a search (never by id)."""
    found = []
    for module in modules(registry):
        rows = rows_of(db, registry, tenant_id, module, query)
        if rows:
            found.append((module, rows))
    return found


def save(
    db: Session,
    tenant: Tenant,
    party: Party,
    registry: WordingRegistry,
    module: str,
    form: Mapping[str, Any],
    actor: service.Actor,
    may_approve: bool,
) -> WordsResult:
    """Validate everything with the kernel's contract, then write one row or none."""
    result = WordsResult()
    if module not in registry.modules():
        result.refused = True
        return result
    workspace.lock_page(db, tenant.id, f"words.{module}")
    if str(form.get("version", "")) != version_of(db, tenant.id, module):
        result.stale = True
        return result
    reason = str(form.get("reason", "")).strip()
    if not reason:
        result.reason_missing = True
        return result
    current = load_words(db, registry, tenant.id, module)
    chosen = dict(current)
    for message_id in registry.word_ids(module):
        token = word_token(message_id)
        if f"d_{token}" in form:
            chosen.pop(message_id, None)
            continue
        text = form.get(f"w_{token}")
        if text is None:
            continue
        text = " ".join(str(text).split())
        shown = current.get(message_id, "")
        if text == shown or (not text and not shown):
            continue
        if not text or text == registry.default_word(message_id):
            chosen.pop(message_id, None)  # back to the shipped word
        else:
            chosen[message_id] = text
    if chosen == current:
        return result
    try:
        registry.validate_words(module, chosen)
    except WordingError as exc:
        result.errors[module] = str(exc)
        for message_id in exc.ids:
            result.field_errors[f"w_{word_token(message_id)}"] = str(exc)
        return result
    try:
        with db.begin_nested():
            if chosen:
                outcome = service.write_setting(
                    db,
                    tenant.id,
                    actor=actor,
                    domain=str(WORDING_DOMAIN),
                    key=words_key(module),
                    value=chosen,
                    reason=reason,
                    may_approve=may_approve,
                )
                result.proposed = not outcome.applied
            else:
                service.clear_setting(
                    db,
                    tenant.id,
                    actor=actor,
                    domain=str(WORDING_DOMAIN),
                    key=words_key(module),
                    reason=reason,
                    may_approve=may_approve,
                )
    except WordingError as exc:
        result.errors[module] = str(exc)
        return result
    result.saved = True
    return result
