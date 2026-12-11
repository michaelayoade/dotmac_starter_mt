"""Governed enable switch and frozen settings of the posting intake (GAP-7 A2).

``set_posting_enabled`` is the only writer of ``enabled.<owner>``. Enabling is
refused until

* an effective timezone and a functional currency exist (R1 Q16);
* the producer's catalogue is registered;
* no producer fact is left outside the ledger: every fact the producer reports as
  *unprojected* is either covered by the signed opening seal or already
  journaled under its identical identity with the same fact digest
  (``source_before_projection_floor``). A non-empty unprojected list alone never
  refuses (R1b section 10): a producer whose history predates its projection
  lists every old fact, and those were journaled by the predecessor writer.

``set_output_tax_timing_baseline`` and this command serialise on the tenant row,
and the baseline refuses while any owner is enabled, so the "no intake row yet"
test cannot race an enable plus a first delivery (R1b nit f).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.idempotency import execute_once, fingerprint_of
from dotmac_kernel.settings_resolver import SettingChangeContext, upsert_by_key
from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from dotmac_accounting.contracts import (
    JournalStatus,
    PostingConfigRefused,
    SetFrozenPostingSetting,
    SetPostingEnabled,
)
from dotmac_accounting.models import (
    JournalEntry,
    PostingIntakeRow,
    PostingOpeningSeal,
)
from dotmac_accounting.posting_catalogue import RoleCatalogueRegistry
from dotmac_accounting.posting_contract import OpeningSealSource
from dotmac_accounting.posting_runtime import (
    ProjectionFloorPort,
    is_enabled,
)
from dotmac_accounting.posting_settings import (
    DOMAIN,
    FROZEN_KEYS,
    FUNCTIONAL_CURRENCY,
    HISTORY_FLOOR,
    OPENING_ITEMS,
    POSTING_TIMEZONE,
    enabled_spec,
)

_SPECS = {
    spec.key: spec
    for spec in (POSTING_TIMEZONE, OPENING_ITEMS, HISTORY_FLOOR, FUNCTIONAL_CURRENCY)
}


_GUARD_CHUNK = 500


def check_enable_guard(
    db: Session,
    scope: TenantScope,
    *,
    owner: str,
    catalogues: RoleCatalogueRegistry,
    projection: ProjectionFloorPort,
    seal_sources: Mapping[str, OpeningSealSource] | None = None,
) -> None:
    from dotmac_accounting.posting_runtime import load_settings

    catalogues.get(owner)  # CatalogueError when the producer catalogue is missing
    settings = load_settings(db, scope.tenant_id)  # raises posting_timezone_unset
    if not settings.functional_currency:
        raise PostingConfigRefused("functional_currency_unset")
    if settings.opening_items == "carried" and owner not in (seal_sources or {}):
        recorded = db.scalar(
            select(PostingOpeningSeal.id)
            .where(
                PostingOpeningSeal.tenant_id == scope.tenant_id,
                PostingOpeningSeal.owner == owner,
            )
            .limit(1)
        )
        if recorded is None:
            # every pre_seal and held_release row would otherwise wait silently
            raise PostingConfigRefused("opening_seal_source_unbound", owner)
    outside = 0
    pending = [
        fact
        for fact in projection.unprojected_facts(db, scope, owner)
        if not fact.covered_by_seal
    ]
    # set-based, in chunks: one query per chunk, not one per fact (R2 nit 4)
    for start in range(0, len(pending), _GUARD_CHUNK):
        chunk = pending[start : start + _GUARD_CHUNK]
        keys = {(f.document_kind, f.document_id, f.version) for f in chunk}
        found = {
            (j.source_document_kind, j.source_document_id, j.source_version): j
            for j in db.scalars(
                select(JournalEntry).where(
                    JournalEntry.tenant_id == scope.tenant_id,
                    JournalEntry.source_owner == owner,
                    tuple_(
                        JournalEntry.source_document_kind,
                        JournalEntry.source_document_id,
                        JournalEntry.source_version,
                    ).in_(keys),
                )
            )
        }
        for fact in chunk:
            journal = found.get((fact.document_kind, fact.document_id, fact.version))
            if (
                journal is None
                or journal.source_fingerprint != fact.fingerprint
                or journal.status not in (JournalStatus.POSTED, JournalStatus.REVERSED)
            ):
                outside += 1
    if outside:
        raise PostingConfigRefused("source_before_projection_floor", f"facts={outside}")


def _freeze_timezone(
    db: Session, scope: TenantScope, command: SetPostingEnabled
) -> None:
    """Write the resolved zone into ``posting_timezone`` when it is empty (R2 F4),
    so the ledger's business dates stop depending on the display preference."""
    from dotmac_kernel.setting_scopes import SettingScope
    from dotmac_kernel.settings_resolver import resolve_strict

    from dotmac_accounting.posting_runtime import (
        resolve_display_timezone_name,
    )

    if str(
        resolve_strict(db, POSTING_TIMEZONE, scope=SettingScope.tenant(scope.tenant_id))
    ):
        return
    upsert_by_key(
        db,
        DOMAIN,
        POSTING_TIMEZONE.key,
        resolve_display_timezone_name(db, scope.tenant_id),
        tenant_id=scope.tenant_id,
        changed_by=SettingChangeContext(
            actor_party_id=command.actor_party_id,
            reason=f"frozen at enable [actor={command.actor}]",
        ),
    )


def _lock_tenant(db: Session, scope: TenantScope) -> None:
    from dotmac_accounting.service import _tenant_lock

    _tenant_lock(db, scope.tenant_id)


def set_posting_enabled(
    db: Session,
    *,
    scope: TenantScope,
    command: SetPostingEnabled,
    catalogues: RoleCatalogueRegistry,
    projection: ProjectionFloorPort,
    seal_sources: Mapping[str, OpeningSealSource] | None = None,
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
) -> bool:
    """Switch ``enabled.<owner>``; returns the new value. Disabling is always
    allowed (the kill switch: facts queue at the producer, delay only)."""
    payload = command.fingerprint_payload()
    owner = str(payload["owner"])

    def operation(session: Session) -> Mapping[str, object]:
        _lock_tenant(session, scope)
        if command.enabled:
            _freeze_timezone(session, scope, command)
            check_enable_guard(
                session,
                scope,
                owner=owner,
                catalogues=catalogues,
                projection=projection,
                seal_sources=seal_sources,
            )
        upsert_by_key(
            session,
            DOMAIN,
            enabled_spec(owner).key,
            command.enabled,
            tenant_id=scope.tenant_id,
            changed_by=SettingChangeContext(
                actor_party_id=command.actor_party_id,
                reason=f"{payload['reason']} [actor={payload['actor']}]",
            ),
        )
        return {"enabled": command.enabled}

    outcome = execute_once(
        db,
        tenant_id=scope.tenant_id,
        scope="accounting.set_posting_enabled",
        key=idempotency_key,
        operation=operation,
        fingerprint=fingerprint_of(payload),
        expires_at=idempotency_expires_at,
    )
    return bool(outcome.result["enabled"])


def set_frozen_posting_setting(
    db: Session,
    *,
    scope: TenantScope,
    command: SetFrozenPostingSetting,
    catalogues: RoleCatalogueRegistry,
    idempotency_key: str,
    idempotency_expires_at: datetime | None,
) -> str:
    """Write a setting that is frozen once the tenant has any intake row."""
    payload = command.fingerprint_payload()
    key = str(payload["key"])
    if key not in FROZEN_KEYS:
        raise PostingConfigRefused("setting_not_frozen_key", key)

    def operation(session: Session) -> Mapping[str, object]:
        _lock_tenant(session, scope)
        # enabling checked these values; changing them while an owner is enabled
        # (even with zero rows) would undo that check (R2 F5)
        if any_owner_enabled(session, scope, catalogues):
            raise PostingConfigRefused("setting_frozen_owner_enabled", key)
        if session.scalar(
            select(PostingIntakeRow.id)
            .where(PostingIntakeRow.tenant_id == scope.tenant_id)
            .limit(1)
        ):
            raise PostingConfigRefused("setting_frozen_intake_exists", key)
        spec = _SPECS[key]
        value = command.value
        if spec.validator is not None:
            try:
                spec.validator(value)
            except ValueError as exc:
                raise PostingConfigRefused("setting_value_invalid", key) from exc
        if spec.allowed is not None and value not in spec.allowed:
            raise PostingConfigRefused("setting_value_invalid", key)
        upsert_by_key(
            session,
            DOMAIN,
            key,
            value,
            tenant_id=scope.tenant_id,
            changed_by=SettingChangeContext(
                actor_party_id=command.actor_party_id,
                reason=f"{payload['reason']} [actor={payload['actor']}]",
            ),
        )
        return {"value": value}

    outcome = execute_once(
        db,
        tenant_id=scope.tenant_id,
        scope="accounting.set_frozen_posting_setting",
        key=idempotency_key,
        operation=operation,
        fingerprint=fingerprint_of(payload),
        expires_at=idempotency_expires_at,
    )
    return str(outcome.result["value"])


def any_owner_enabled(
    db: Session, scope: TenantScope, catalogues: RoleCatalogueRegistry
) -> bool:
    return any(is_enabled(db, scope.tenant_id, o) for o in sorted(catalogues.owners()))


__all__ = [
    "any_owner_enabled",
    "check_enable_guard",
    "set_frozen_posting_setting",
    "set_posting_enabled",
]
