"""Brand Profiles' answer to the kernel's brand question (`BrandSource`).

The kernel asks `resolve(db, tenant_id, scopes, as_of)` once per page and
`legal_identity(db, tenant_id, scope=..., as_of=...)` when a document needs a
company. This class answers from the versioned tenant profiles and the app's
product defaults, and nothing else: no `brand.json`, no `BRAND_*`, no stored
`ui_branding`.

## One query per read

Every scope in the chain is fetched by ONE statement that returns each profile
with the version in force (the current one, or the latest that had started by
`as_of`), whatever its state. Precedence, locks and defaults are then applied in
memory. The statement includes retired and draft profiles on purpose: the
reported `version` is the newest start time among them, so retiring a brand
changes the version (and so every link built from it) just as saving one does.

## Which brand wins

Per field, narrowest scope first, then the product default (the broadest level,
which never locks). A tenant's lock beats every narrower scope (see
`service.resolve`). With no profile at all the answer is the product default,
which must carry a display name; there is no neutral "Starter" fallback here.

## Scopes name WHICH level

`BrandScope("reseller", "<id>")` is one reseller; another reseller is another
scope. `scope_id` is `None` only for a level with one place (the tenant itself).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from dotmac_kernel.brand_identity import (
    LEVEL_PRODUCT,
    LEVEL_TENANT,
    BrandIdentity,
    BrandIdentityError,
    BrandScope,
    LegalIdentity,
)
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from dotmac_brand_profiles.brand_values import is_hex_colour
from dotmac_brand_profiles.models import (
    BrandProfile,
    BrandProfileVersion,
    ProfileStatus,
)
from dotmac_brand_profiles.service import resolve

logger = logging.getLogger(__name__)


def _is_web_address(value: str) -> bool:
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 - raises for a bad port
    except ValueError:
        return False
    return parts.scheme.lower() in {"http", "https"} and bool(parts.hostname)


#: Module field -> kernel identity field. The only place the two vocabularies meet.
_TO_IDENTITY: Mapping[str, str] = {
    "display_name": "display_name",
    "tagline": "tagline",
    "product_name": "product_name",
    "logo_file_ref": "logo",
    "dark_logo_file_ref": "logo_dark",
    "icon_file_ref": "icon",
    "primary_hex": "primary_color",
    "accent_hex": "accent_color",
    "support_email": "support_email",
    "support_phone": "support_phone",
    "support_url": "support_web",
    "sender_name": "sender_name",
    "sender_email": "sender_email",
}

#: Structured address keys shown first, in this order; any other key follows,
#: sorted. The structured address stays in this module; only lines cross.
ADDRESS_KEY_ORDER: tuple[str, ...] = (
    "line1",
    "line2",
    "line3",
    "line4",
    "line5",
    "line6",
    "street",
    "city",
    "region",
    "state",
    "postcode",
    "postal_code",
    "country",
)


@dataclass(frozen=True, slots=True)
class BrandDefaults:
    """The product's own identity, the broadest level. It must carry a display
    name: a nameless default would show a blank brand on error pages."""

    display_name: str
    product_name: str | None = None
    tagline: str | None = None
    primary_color: str | None = None
    accent_color: str | None = None
    support_email: str | None = None
    support_phone: str | None = None
    support_web: str | None = None
    sender_name: str | None = None
    sender_email: str | None = None

    def __post_init__(self) -> None:
        if not (self.display_name or "").strip():
            raise BrandIdentityError("a product default brand needs a display name")


def address_lines(address: Any) -> tuple[str, ...]:
    """The one place a structured address becomes display lines."""
    if address is None:
        return ()
    if isinstance(address, str):
        return tuple(line.strip() for line in address.splitlines() if line.strip())
    if isinstance(address, Mapping):
        ordered = [key for key in ADDRESS_KEY_ORDER if key in address]
        ordered += sorted(key for key in address if key not in ADDRESS_KEY_ORDER)
        return tuple(
            text for key in ordered if (text := str(address[key] or "").strip())
        )
    return tuple(str(line).strip() for line in address if str(line).strip())


def _scope_key(scope: BrandScope) -> tuple[str, UUID | None]:
    if scope.scope_id is None:
        return (scope.level, None)
    try:
        return (scope.level, UUID(scope.scope_id))
    except ValueError as error:
        raise BrandIdentityError(
            f"scope id for level {scope.level!r} is not an identifier"
        ) from error


def _moment(as_of: datetime | None) -> datetime | None:
    if as_of is None:
        return None
    return as_of.replace(tzinfo=UTC) if as_of.tzinfo is None else as_of.astimezone(UTC)


def _in_force(
    db: Session,
    tenant_id: UUID,
    keys: Sequence[tuple[str, UUID | None]],
    as_of: datetime | None,
) -> list[tuple[tuple[str, UUID | None], BrandProfile, BrandProfileVersion]]:
    """ONE statement: every profile of the listed scopes with its version in force."""
    wanted = or_(
        *(
            and_(
                BrandProfile.scope_type == level,
                BrandProfile.scope_id == scope_id
                if scope_id is not None
                else BrandProfile.scope_id.is_(None),
            )
            for level, scope_id in keys
        )
    )
    if as_of is None:
        join = and_(
            BrandProfileVersion.profile_id == BrandProfile.id,
            BrandProfileVersion.version == BrandProfile.record_version,
        )
    else:
        latest = (
            select(func.max(BrandProfileVersion.version))
            .where(
                BrandProfileVersion.profile_id == BrandProfile.id,
                BrandProfileVersion.started_at <= _moment(as_of),
            )
            .correlate(BrandProfile)
            .scalar_subquery()
        )
        join = and_(
            BrandProfileVersion.profile_id == BrandProfile.id,
            BrandProfileVersion.version == latest,
        )
    rows = db.execute(
        select(BrandProfile, BrandProfileVersion)
        .join(BrandProfileVersion, join)
        .where(BrandProfile.tenant_id == tenant_id, wanted)
        .order_by(BrandProfile.profile_code)
    ).all()
    return [((head.scope_type, head.scope_id), head, version) for head, version in rows]


def _epoch_ms(moment: datetime) -> int:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return int(moment.timestamp() * 1000)


class BrandProfilesSource:
    """Implements `dotmac_kernel.brand_identity.BrandSource`."""

    def __init__(self, product_defaults: BrandDefaults) -> None:
        self._defaults = product_defaults

    def defaults(self) -> BrandIdentity:
        values = {
            name: getattr(self._defaults, name)
            for name in _TO_IDENTITY.values()
            if getattr(self._defaults, name, None)
        }
        return BrandIdentity(**values, sources=dict.fromkeys(values, LEVEL_PRODUCT))

    def resolve(
        self,
        db: Session,
        tenant_id: UUID,
        scopes: Sequence[BrandScope] = (),
        as_of: datetime | None = None,
    ) -> BrandIdentity:
        chain = tuple(scopes) or (BrandScope(LEVEL_TENANT),)
        keys = [_scope_key(scope) for scope in chain]
        if len(set(keys)) != len(keys):
            raise BrandIdentityError("a scope is named twice in the chain")
        found = _in_force(db, tenant_id, keys, as_of)

        layers: list[tuple[str, BrandProfileVersion]] = []
        for key in keys:
            for found_key, _head, version in found:
                if found_key == key and version.status == ProfileStatus.ACTIVE.value:
                    layers.append((key[0], version))
        resolved = resolve(layers)

        values: dict[str, Any] = {}
        sources: dict[str, str] = {}
        for field, value in resolved.values.items():
            target = _TO_IDENTITY.get(field)
            if target is not None:
                values[target] = value
                sources[target] = resolved.sources[field]
        defaults = self.defaults()
        for target in _TO_IDENTITY.values():
            if target not in values and getattr(defaults, target) is not None:
                values[target] = getattr(defaults, target)
                sources[target] = LEVEL_PRODUCT
        # A stored colour that is not #RRGGBB (written before the check, or by
        # another writer) must never break a page: use the broader default.
        for name in ("primary_color", "accent_color"):
            if name in values and not is_hex_colour(values[name]):
                logger.warning("brand colour unreadable field=%s", name)
                fallback = getattr(defaults, name)
                if fallback is None:
                    del values[name]
                    sources.pop(name, None)
                else:
                    values[name] = fallback
                    sources[name] = LEVEL_PRODUCT
        web = values.get("support_web")
        if web is not None and not _is_web_address(str(web)):
            logger.warning("brand web address unreadable")
            fallback = defaults.support_web
            if fallback is None:
                del values["support_web"]
                sources.pop("support_web", None)
            else:
                values["support_web"] = fallback
                sources["support_web"] = LEVEL_PRODUCT
        version = max((_epoch_ms(v.started_at) for _, _, v in found), default=0)
        return BrandIdentity(**values, version=version, sources=sources)

    def legal_identity(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        scope: BrandScope,
        as_of: datetime | None = None,
    ) -> LegalIdentity | None:
        key = _scope_key(scope)
        for found_key, _head, version in _in_force(db, tenant_id, [key], as_of):
            if found_key != key or version.status != ProfileStatus.ACTIVE.value:
                continue
            name = (version.legal_name or "").strip()
            lines = address_lines(version.legal_address)
            if name and lines:
                return LegalIdentity(
                    legal_name=name,
                    legal_address=lines,
                    level=scope.level,
                    version=_epoch_ms(version.started_at),
                    scope_id=scope.scope_id,
                )
        return None


def brand_source(*, product_defaults: BrandDefaults) -> BrandProfilesSource:
    """The one line an app writes: `branding=brand_source(product_defaults=...)`."""
    return BrandProfilesSource(product_defaults)


__all__ = [
    "ADDRESS_KEY_ORDER",
    "BrandDefaults",
    "BrandProfilesSource",
    "address_lines",
    "brand_source",
]
