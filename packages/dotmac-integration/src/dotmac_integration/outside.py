"""What went wrong outside: refused actions, rejected calls, failed reads.

One row for each connection, kind and reason, counted. No content of a call or
message and no password is kept: the reason code, and for a rejected call its
size. Noting never breaks the work it is noting about.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.keeping_times import removal_held
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy.exc import IntegrityError

from dotmac_integration.models import TenantOutsideFault
from dotmac_integration.planes import bindings, installations

logger = logging.getLogger(__name__)

_DOMAIN: Final = SettingDomain("integration")


def _number(key: str, label: str, default: int, most: int) -> SettingSpec[int]:
    return SettingSpec(
        domain=_DOMAIN,
        key=key,
        value_type=SettingValueType("integer"),
        default=default,
        label=label,
        min_value=1,
        max_value=most,
    )


ALARM_COUNT: Final = _number(
    "outside.alarm_count", "Failures that raise an alarm", 20, 100_000
)
ALARM_WINDOW: Final = _number(
    "outside.alarm_window_minutes", "Counted over (minutes)", 60, 10_080
)
KEEP_DAYS: Final = _number("outside.keep_days", "Keep failures (days)", 30, 3650)
register_specs([ALARM_COUNT, ALARM_WINDOW, KEEP_DAYS])

_REASONS: Final = {
    "signature_rejected": "A call whose signature did not match",
    "device_busy": "The device was busy",
}


def reason_of(code: str) -> str:
    return (_REASONS.get(code) or code.replace("_", " ").capitalize())[:200]


def note(
    db: Any,
    *,
    tenant_id: UUID,
    binding_id: UUID,
    kind: str,
    code: str,
    size: int | None = None,
    retry_id: UUID | None = None,
    now: datetime | None = None,
) -> None:
    """Count one failure of one connection."""
    now = now or datetime.now(UTC)
    bound, installed = bindings(tenant_id), installations(tenant_id)
    found = db.execute(
        sa.select(installed.id, installed.name, bound.capability_id)
        .join(bound, bound.installation_id == installed.id)
        .where(bound.tenant_id == tenant_id, bound.id == binding_id)
    ).first()
    if found is None:
        return
    code = (code or "unknown")[:120]
    same = sa.select(TenantOutsideFault).where(
        TenantOutsideFault.tenant_id == tenant_id,
        TenantOutsideFault.installation_id == found.id,
        TenantOutsideFault.kind == kind,
        TenantOutsideFault.capability_id == found.capability_id,
        TenantOutsideFault.code == code,
    )
    row = db.scalar(same.with_for_update())
    if row is None:
        try:
            with conflict_savepoint(db):
                db.add(
                    TenantOutsideFault(
                        tenant_id=tenant_id,
                        installation_id=found.id,
                        connection=found.name,
                        kind=kind,
                        capability_id=found.capability_id,
                        code=code,
                        reason=reason_of(code),
                        times=1,
                        recent=1,
                        recent_since=now,
                        first_at=now,
                        last_at=now,
                        size=size,
                        retry_id=retry_id,
                    )
                )
                db.flush()
            return
        except IntegrityError:
            row = db.scalar(same.with_for_update())
    window = timedelta(minutes=resolve(db, ALARM_WINDOW, tenant_id=tenant_id))
    since = row.recent_since
    if since.tzinfo is None:  # SQLite keeps no zone
        since = since.replace(tzinfo=UTC)
    if now - since > window:
        row.recent, row.recent_since = 0, now
    row.times += 1
    row.recent += 1
    row.last_at = now
    row.connection, row.size, row.retry_id = found.name, size, retry_id
    db.flush()


def noting(
    open_session: Callable[[], AbstractContextManager[Any]], **failure: Any
) -> None:
    """:func:`note` in its own save, for a worker that must carry on."""
    try:
        with open_session() as db:
            note(db, **failure)
    except Exception:
        logger.warning("a failure outside was not counted", exc_info=True)


class Rising:
    """Which connections fail far more than usual, for whoever raises alarms."""

    def rising(self, db: Any, tenant_id: UUID) -> list[str]:
        count = resolve(db, ALARM_COUNT, tenant_id=tenant_id)
        window = timedelta(minutes=resolve(db, ALARM_WINDOW, tenant_id=tenant_id))
        return sorted(
            {
                f"connection {name}"
                for name in db.scalars(
                    sa.select(TenantOutsideFault.connection).where(
                        TenantOutsideFault.tenant_id == tenant_id,
                        TenantOutsideFault.recent >= count,
                        TenantOutsideFault.recent_since >= datetime.now(UTC) - window,
                    )
                )
            }
        )


def clear_old(db: Any, tenant_id: UUID) -> int:
    if removal_held(db, tenant_id):  # a legal hold
        return 0
    days = resolve(db, KEEP_DAYS, tenant_id=tenant_id)
    return db.execute(
        sa.delete(TenantOutsideFault).where(
            TenantOutsideFault.tenant_id == tenant_id,
            TenantOutsideFault.last_at < datetime.now(UTC) - timedelta(days=days),
        )
    ).rowcount
