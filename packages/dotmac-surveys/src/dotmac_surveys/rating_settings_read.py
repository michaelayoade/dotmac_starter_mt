"""Reads the tenant's rating settings; the defaults when no row exists."""

from __future__ import annotations

from dataclasses import replace
from uuid import UUID

from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_surveys.contracts import RatingSettings
from dotmac_surveys.limits import (
    RATING_COMMENT,
    RATING_ENABLED,
    RATING_EXPIRES_DAYS,
    RATING_POSITIVE_FROM,
    RATING_SCALE,
)
from dotmac_surveys.models import RatingSettingsRow


def settings_of(row: RatingSettingsRow) -> RatingSettings:
    return RatingSettings(
        enabled=row.enabled,
        scale=row.scale,
        positive_from=row.positive_from,
        comment_allowed=row.comment_allowed,
        expires_days=row.expires_days,
        subjects=tuple(str(value) for value in row.subjects or ()),
        version=row.version,
    )


def read_rating_settings(db: Session, tenant_id: UUID) -> RatingSettings:
    """What an administrator chooses is on the settings page; what is rated is
    kept in the row. Without a row, tickets are what is rated."""
    row = db.scalar(
        select(RatingSettingsRow).where(RatingSettingsRow.tenant_id == tenant_id)
    )
    held = settings_of(row) if row is not None else RatingSettings(subjects=("ticket",))
    scale = int(resolve(db, RATING_SCALE, tenant_id=tenant_id))
    return replace(
        held,
        enabled=bool(resolve(db, RATING_ENABLED, tenant_id=tenant_id)),
        scale=scale,
        positive_from=min(
            int(resolve(db, RATING_POSITIVE_FROM, tenant_id=tenant_id)), scale
        ),
        comment_allowed=bool(resolve(db, RATING_COMMENT, tenant_id=tenant_id)),
        expires_days=int(resolve(db, RATING_EXPIRES_DAYS, tenant_id=tenant_id)) or None,
    )


__all__ = ["read_rating_settings", "settings_of"]
