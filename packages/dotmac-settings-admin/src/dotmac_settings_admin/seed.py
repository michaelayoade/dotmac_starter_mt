"""A default is never stored: the start removes the rows it once wrote.

The reference app's start used to store every setting's default as a platform
row, so a changed default never arrived and the rows looked like somebody's
choice (D-1667). Only a row that is surely the start's own goes: a platform row
whose whole history is one "created" line by no person, without reason or
request, still holding the value that line says. A secret, a setting with its
own command, a module's switch and every organisation's row are never touched.

Called from the app lifespan (gated by `settings.seed_on_startup`), never at
import time, on THIS PROCESS's bound platform session. Once every installation
has started on this version it can go.
"""

from __future__ import annotations

import json
import logging

from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.module_choice import DOMAIN as INSTALLATION
from dotmac_kernel.monitoring.redaction import declare_constants
from dotmac_kernel.session_runtime import resolve_database_runtime
from dotmac_kernel.settings_admin import all_specs
from dotmac_kernel.settings_models import (
    DomainSetting,
    DomainSettingHistory,
    SettingChangeAction,
)
from dotmac_kernel.settings_resolver import (
    SettingChangeContext,
    SettingSpec,
    clear_by_key,
    resolve,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

#: The reason on the history line of a removed row.
NOT_STORED = "a default is not stored"


def _ours(db: Session, spec: SettingSpec) -> bool:
    """Whether the platform row of ``spec`` is one the start wrote. The row is
    locked, so of two starts at once one removes it and one finds it gone."""
    row = db.scalar(
        select(DomainSetting)
        .where(
            DomainSetting.tenant_id.is_(None),
            DomainSetting.scope_kind == "platform",
            DomainSetting.domain == spec.domain,
            DomainSetting.key == spec.key,
        )
        .with_for_update()
    )
    if row is None:
        return False
    lines = db.scalars(
        select(DomainSettingHistory).where(DomainSettingHistory.setting_id == row.id)
    ).all()
    if not lines:
        logger.warning(
            "Stored without a history line, so it stays: %s/%s", spec.domain, spec.key
        )
        return False
    line = lines[0]
    stored = row.value_text if row.value_json is None else json.dumps(row.value_json)
    return (
        len(lines) == 1
        and line.action == SettingChangeAction.create
        and line.changed_by_party_id is None
        and not line.change_reason
        and not line.request_id
        and line.value_after == stored
    )


def _say_what_changed(spec: SettingSpec, before: object, now: object) -> None:
    """One warning where a removal changed what runs, so somebody can put it
    back. The log writes the names and the values the code lists; another text
    is hidden there and stands in the removal's history line."""
    words = [str(spec.domain), spec.key, *(spec.allowed or ()), spec.default]
    declare_constants(w for w in words if isinstance(w, str) and 0 < len(w) <= 128)
    logger.warning(
        "A stored default was removed and what runs changed, %s, %s. "
        "Before %s, now %s. The removed value is in the settings' history.",
        str(spec.domain),
        spec.key,
        before,
        now,
    )


def clear_stored_defaults() -> None:
    try:
        with resolve_database_runtime().platform_session() as db:
            for spec in sorted(all_specs(), key=lambda s: (str(s.domain), s.key)):
                if (
                    spec.owned_by
                    or spec.is_secret
                    or spec.domain == INSTALLATION
                    or not _ours(db, spec)
                ):
                    continue
                before = resolve(db, spec, tenant_id=None)
                try:
                    clear_by_key(
                        db,
                        spec.domain,
                        spec.key,
                        tenant_id=None,
                        changed_by=SettingChangeContext(reason=NOT_STORED),
                    )
                except BadRequestError as exc:  # what then holds is refused
                    logger.warning(
                        "Stored default stays: %s/%s: %s", spec.domain, spec.key, exc
                    )
                    continue
                now = resolve(db, spec, tenant_id=None)
                if now != before:
                    _say_what_changed(spec, before, now)
    except Exception:
        logger.exception("Failed to remove stored setting defaults")
        raise
