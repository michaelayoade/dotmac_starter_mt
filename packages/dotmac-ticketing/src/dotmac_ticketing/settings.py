"""The per-tenant ticket settings, with the module defaults.

One row per tenant in typed columns. ``read_settings`` returns the module
defaults when there is no row, so a tenant that never opened the page behaves as
the module says. Every function runs in the CALLER's save (flush only, never
commit or open a savepoint) and takes ``scope`` as a keyword.
"""

from __future__ import annotations

import dataclasses
from dataclasses import asdict
from typing import Any
from uuid import uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from dotmac_ticketing.contracts import (
    DuplicateWeights,
    Holds,
    TicketActor,
    TicketSettings,
)
from dotmac_ticketing.lifecycle import Channel, Status
from dotmac_ticketing.models import TicketSettingsRow
from dotmac_ticketing.rights import require_administer

_PLAIN = (
    "confirmation_enabled",
    "confirmation_hours",
    "auto_confirm",
    "confirmation_link_hours",
    "waiting_reason_required",
    "stops_waiting",
    "stops_on_hold",
    "stops_pending",
    "cancel_reason_required",
    "category_required",
    "description_internal_default",
    "duplicate_warn",
    "duplicate_likely",
    "duplicate_candidates",
    "duplicate_shown",
    "duplicate_block",
    "bulk_limit",
    "portal_reports",
    "return_levels",
    "return_reference_levels",
    "return_languages",
    "return_devices",
)
#: The statuses the module moves tickets to by itself (opening, reopening,
#: confirming, closing, cancelling, merging): they cannot be switched off.
REQUIRED_STATUSES: tuple[str, ...] = (
    Status.NEW.value,
    Status.OPEN.value,
    Status.RESOLVED.value,
    Status.CLOSED.value,
    Status.CANCELLED.value,
    Status.MERGED.value,
)
_LABEL_MAX = 60
_WEIGHT_KEYS = (
    "title_exact",
    "title_similar",
    "text_exact",
    "text_similar",
    "category",
    "shared_tag",
    "shared_tag_max",
    "active",
)


def _tenant(scope: TenantScope):
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-ticketing requires an explicit TenantScope")
    return scope.tenant_id


def _weights_from(raw: object) -> DuplicateWeights:
    data: dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
    base = DuplicateWeights()
    kwargs: dict[str, Any] = {
        k: int(data[k]) for k in _WEIGHT_KEYS if isinstance(data.get(k), int)
    }
    links = tuple(
        (str(kind), int(weight)) for kind, weight in data.get("links", ()) or ()
    )
    return DuplicateWeights(
        **{
            **asdict(base),
            **kwargs,
            "links": links,
            "exclusive": tuple(str(k) for k in data.get("exclusive", ()) or ()),
            "similar_required": tuple(
                str(k) for k in data.get("similar_required", ()) or ()
            ),
        }
    )


def _weights_to(weights: DuplicateWeights) -> dict[str, object]:
    out: dict[str, object] = {k: getattr(weights, k) for k in _WEIGHT_KEYS}
    out["links"] = [[kind, weight] for kind, weight in weights.links]
    out["exclusive"] = list(weights.exclusive)
    out["similar_required"] = list(weights.similar_required)
    return out


def _reason_labels(raw: object) -> tuple[tuple[str, str], ...]:
    data = raw.get("reason") if isinstance(raw, dict) else None
    if not isinstance(data, dict):
        return ()
    return tuple(sorted((str(k), str(v)) for k, v in data.items()))


def _extra(settings: TicketSettings, labels: object) -> dict[str, object]:
    """The columns that are not plain: the tenant's labels keep any other words
    already stored and only the reason wording is replaced."""
    merged: dict[str, object] = dict(labels) if isinstance(labels, dict) else {}
    merged["reason"] = dict(settings.reason_labels)
    return {
        "disabled_statuses": sorted(set(settings.disabled_statuses)),
        "default_channel": settings.default_channel,
        "labels": merged,
    }


def _view(row: TicketSettingsRow) -> TicketSettings:
    return TicketSettings(
        **{name: getattr(row, name) for name in _PLAIN},
        disabled_statuses=tuple(sorted(row.disabled_statuses or ())),
        default_channel=row.default_channel,
        reason_labels=_reason_labels(row.labels),
        duplicate_weights=_weights_from(row.duplicate_weights),
        version=row.version,
    )


def _row(db: Session, scope: TenantScope) -> TicketSettingsRow | None:
    tenant = _tenant(scope)
    return db.scalar(
        select(TicketSettingsRow).where(TicketSettingsRow.tenant_id == tenant)
    )


def read_settings(db: Session, *, scope: TenantScope) -> TicketSettings:
    """The tenant's row, or the module defaults when there is none."""
    row = _row(db, scope)
    return _view(row) if row is not None else TicketSettings()


def ensure_defaults(db: Session, *, scope: TenantScope) -> TicketSettings:
    """Make the tenant's row if it is missing (the defaults), once, even when two
    requests race: the loser's insert does nothing and both read the one row."""
    tenant = _tenant(scope)
    defaults = TicketSettings()
    db.execute(
        insert(TicketSettingsRow)
        .values(
            id=uuid4(),
            tenant_id=tenant,
            **{name: getattr(defaults, name) for name in _PLAIN},
            duplicate_weights=_weights_to(defaults.duplicate_weights),
            **_extra(defaults, {}),
        )
        .on_conflict_do_nothing(index_elements=["tenant_id"])
    )
    db.flush()
    row = _row(db, scope)
    assert row is not None
    db.refresh(row)
    return _view(row)


def _check(settings: TicketSettings) -> None:
    if settings.category_required not in ("never", "requesters", "always"):
        raise BadRequestError("category_required is never, requesters or always")
    for name in (
        "confirmation_hours",
        "confirmation_link_hours",
        "duplicate_candidates",
        "duplicate_shown",
        "bulk_limit",
    ):
        if getattr(settings, name) < 1:
            raise BadRequestError(f"{name} must be at least 1")
    if not 0 <= settings.duplicate_warn <= settings.duplicate_likely <= 100:
        raise BadRequestError("duplicate scores need 0 <= warn <= likely <= 100")
    for key in _WEIGHT_KEYS:
        if getattr(settings.duplicate_weights, key) < 0:
            raise BadRequestError("a duplicate weight cannot be negative")
    if any(weight < 0 for _, weight in settings.duplicate_weights.links):
        raise BadRequestError("a duplicate weight cannot be negative")
    known = {s.value for s in Status}
    for code in settings.disabled_statuses:
        if code not in known:
            raise BadRequestError(f"unknown status {code!r}")
        if code in REQUIRED_STATUSES:
            raise BadRequestError(f"the module needs the {code!r} status itself")
    if settings.default_channel is not None and settings.default_channel not in {
        c.value for c in Channel
    }:
        raise BadRequestError("default_channel is not a known channel")
    for _, label in settings.reason_labels:
        if not label.strip() or len(label.strip()) > _LABEL_MAX:
            raise BadRequestError(f"a reason label is 1 to {_LABEL_MAX} characters")


def _check_reason_codes(
    db: Session, scope: TenantScope, settings: TicketSettings
) -> None:
    from dotmac_ticketing import reasons

    known = reasons.known_reason_codes(db, scope=scope)
    for code, _ in settings.reason_labels:
        if code not in known:
            raise BadRequestError(f"unknown reason code {code!r}")


def statuses_in_use(db: Session, *, scope: TenantScope) -> tuple[Status, ...]:
    """The statuses that can be chosen now: all of them but the ones the tenant
    switched off. Tickets already in a switched-off status keep it."""
    off = set(read_settings(db, scope=scope).disabled_statuses)
    return tuple(s for s in Status if s.value not in off)


def save_settings(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    settings: TicketSettings,
    expected_version: int,
) -> TicketSettings:
    """Replace the tenant's settings. ``expected_version`` is the version read
    (1 for a tenant that has no row yet); a stale one is refused."""
    require_administer(actor, holds)
    _check(settings)
    _check_reason_codes(db, scope, settings)
    settings = dataclasses.replace(
        settings,
        reason_labels=tuple(sorted((c, v.strip()) for c, v in settings.reason_labels)),
        disabled_statuses=tuple(sorted(set(settings.disabled_statuses))),
    )
    current = ensure_defaults(db, scope=scope)
    if current.version != expected_version:
        raise ConflictError(
            f"settings are at version {current.version}, not {expected_version}"
        )
    stored = _row(db, scope)
    stored_labels = stored.labels if stored is not None else {}
    if dataclasses.replace(settings, version=current.version) == current:
        return current  # nothing changes: no new version
    result = db.execute(
        update(TicketSettingsRow)
        .where(
            TicketSettingsRow.tenant_id == _tenant(scope),
            TicketSettingsRow.version == expected_version,
        )
        .values(
            **{name: getattr(settings, name) for name in _PLAIN},
            duplicate_weights=_weights_to(settings.duplicate_weights),
            **_extra(settings, stored_labels),
            version=expected_version + 1,
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        raise ConflictError("settings changed while they were being saved")
    db.flush()
    row = _row(db, scope)
    assert row is not None
    db.refresh(row)
    return _view(row)
