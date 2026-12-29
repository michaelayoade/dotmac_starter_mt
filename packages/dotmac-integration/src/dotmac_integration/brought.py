"""What a connector brings in that may hold secrets.

A connector hands such content to ``export_sink.sink`` and answers with a
reference only. It is sealed with the app's own key, as a hidden value is, kept until an
end date and handed only to the module that asked for it. No key, no export.
The content is never logged, observed or put in an error's words.
"""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import settings_crypto
from dotmac_kernel.keeping_times import removal_held
from dotmac_kernel.record_secrets import open_secret_of, put_secret
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)

from dotmac_integration.models import TenantBroughtContent

MAX_BYTES: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="content.max_bytes",
    value_type=SettingValueType("integer"),
    default=4_000_000,
    label="Largest export a connection may bring in, in bytes",
    description="A larger export is refused and nothing of it is kept.",
    min_value=1024,
    max_value=20_000_000,
)
register_specs([MAX_BYTES])


def limit_for(db: Any, tenant_id: UUID) -> int:
    """The size limit; ``LookupError("no_key")`` before any device is asked when
    there is nothing to seal with."""
    try:
        active = settings_crypto.keyring().active(tenant_id)
    except settings_crypto.KeyringError:
        active = None
    if active is None:
        raise LookupError("no_key")
    return int(resolve(db, MAX_BYTES, tenant_id=tenant_id))


def keep(
    db: Any,
    tenant_id: UUID,
    reference: str,
    *,
    owner: str,
    installation_id: UUID,
    capability_id: str,
    content: bytes,
    expires_at: datetime,
) -> None:
    row = TenantBroughtContent(
        id=UUID(reference),
        tenant_id=tenant_id,
        owner=owner,
        installation_id=installation_id,
        capability_id=capability_id,
        sha256=hashlib.sha256(content).hexdigest(),
        size=len(content),
        brought_at=datetime.now(UTC),
        expires_at=expires_at,
    )
    try:
        put_secret(row, "content_secret_sealed", base64.b64encode(content).decode())
    except settings_crypto.SettingsEncryptionError:
        raise LookupError("no_key") from None
    db.add(row)
    db.flush()


def _held(db: Any, tenant_id: UUID, reference: str, owner: str) -> Any:
    found = db.scalar(
        sa.select(TenantBroughtContent).where(
            TenantBroughtContent.tenant_id == tenant_id,
            TenantBroughtContent.id == UUID(reference),
            TenantBroughtContent.owner == owner,
        )
    )
    if found is None:
        raise LookupError("not_kept")
    return found


def opened(db: Any, tenant_id: UUID, reference: str, *, owner: str) -> bytes:
    """The content, to the module that asked and before its end date."""
    row = _held(db, tenant_id, reference, owner)
    ends = row.expires_at
    if ends.tzinfo is None:
        ends = ends.replace(tzinfo=UTC)
    if ends <= datetime.now(UTC):
        raise LookupError("not_kept")
    try:
        text = open_secret_of(row, "content_secret_sealed")
    except settings_crypto.SealedValueError:
        raise LookupError("not_opened") from None
    if text is None:
        raise LookupError("not_kept")
    return base64.b64decode(text)


def keep_until(
    db: Any, tenant_id: UUID, reference: str, *, owner: str, expires_at: datetime
) -> None:
    _held(db, tenant_id, reference, owner).expires_at = expires_at
    db.flush()


def discard(db: Any, tenant_id: UUID, reference: str, *, owner: str) -> None:
    db.execute(
        sa.delete(TenantBroughtContent).where(
            TenantBroughtContent.tenant_id == tenant_id,
            TenantBroughtContent.id == UUID(reference),
            TenantBroughtContent.owner == owner,
        )
    )


def clear_expired(db: Any, tenant_id: UUID) -> int:
    if removal_held(db, tenant_id):  # a legal hold
        return 0
    return int(
        db.execute(
            sa.delete(TenantBroughtContent).where(
                TenantBroughtContent.tenant_id == tenant_id,
                TenantBroughtContent.expires_at <= datetime.now(UTC),
            )
        ).rowcount
    )


__all__ = [
    "MAX_BYTES",
    "clear_expired",
    "discard",
    "keep",
    "keep_until",
    "limit_for",
    "opened",
]
