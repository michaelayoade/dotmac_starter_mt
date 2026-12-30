"""The brand identity contract: the kernel asks, a brand source answers.

The kernel owns the QUESTION and the per-request read; whichever module holds
the values (in Dotmac's apps, Brand Profiles) owns the values, precedence,
locks and history. The kernel imports no module: the app names the answerer
once, on ``ProductAssemblySpec.branding``, and ``create_app`` stores it on
``app.state.brand_source``. Other modules (documents, templates, e-mail) call
the kernel, never the brand module, so modules stay independent of each other.

Two shapes cross the boundary and both are frozen and complete:

``BrandIdentity``
    Display identity: names, file references, colours, support and sender
    details, the version it was read at, and the LEVEL each field came from.
    Fields are decided separately, most specific level first; that ordering,
    the locks and the product defaults are the source's business, not ours.

``LegalIdentity``
    A legal name and legal address that always travel TOGETHER from one level.
    One company's name is never paired with another's address, so a half
    identity cannot be constructed.

With NO source set, nothing here is used and the kernel behaves exactly as it
did before (``brand.json``, ``BRAND_*`` and the stored ``ui_branding`` value).
With a source set, those three are ignored (but for ``BRAND_APP_URL``, the
installation's own address) and the names (never the values) of
any still present are logged once.

Pure contract: no ORM, no templating, no I/O of its own.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final, Protocol, runtime_checkable
from uuid import UUID

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

#: Public addresses a brand source's web part serves. They take NO file number:
#: the host decides the tenant and only the current version's file is sent.
THEME_PATH: Final[str] = "/branding/theme.css"
LOGO_PATH: Final[str] = "/branding/logo"
LOGO_DARK_PATH: Final[str] = "/branding/logo-dark"
ICON_PATH: Final[str] = "/branding/icon"

#: The identity fields a level may supply, in a stable order.
BRAND_FIELDS: Final[tuple[str, ...]] = (
    "display_name",
    "tagline",
    "product_name",
    "logo",
    "logo_dark",
    "icon",
    "primary_color",
    "accent_color",
    "support_email",
    "support_phone",
    "support_web",
    "sender_name",
    "sender_email",
)

#: Levels, broadest first. A source may name others (a customer organisation);
#: these are the ones the kernel itself recognises.
LEVEL_PRODUCT: Final[str] = "product"
LEVEL_KERNEL: Final[str] = "kernel"
LEVEL_TENANT: Final[str] = "tenant"
LEVEL_RESELLER: Final[str] = "reseller"

_HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")
_LEVEL = re.compile(r"^[a-z][a-z0-9_]*$")

#: Legacy names a source makes inert. Only NAMES are ever logged. Not
#: ``BRAND_APP_URL``: with a source too it is this installation's own address.
_LEGACY_ENV_NAMES: Final[tuple[str, ...]] = (
    "BRAND_NAME",
    "BRAND_TAGLINE",
    "BRAND_PRIMARY_COLOR",
    "BRAND_ACCENT_COLOR",
    "BRAND_SUPPORT_EMAIL",
    "BRAND_CONFIG_PATH",
)


class BrandIdentityError(ValueError):
    """A brand identity or its source is incoherent."""


@dataclass(frozen=True, slots=True)
class BrandIdentity:
    """One resolved display identity. Every text field is ``None`` when no level
    supplied it; the kernel then falls back to its own neutral default."""

    display_name: str | None = None
    tagline: str | None = None
    product_name: str | None = None
    logo: str | None = None
    logo_dark: str | None = None
    icon: str | None = None
    primary_color: str | None = None
    accent_color: str | None = None
    support_email: str | None = None
    support_phone: str | None = None
    support_web: str | None = None
    sender_name: str | None = None
    sender_email: str | None = None
    #: The version this was read at; changes with every saved edit, so every
    #: link built from it is new when the brand is.
    version: int = 0
    #: field name -> the level it came from (``product``, ``tenant``, ...).
    sources: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.version < 0:
            raise BrandIdentityError("brand version cannot be negative")
        for name in ("primary_color", "accent_color"):
            value = getattr(self, name)
            if value is not None and not _HEX_COLOR.fullmatch(value):
                raise BrandIdentityError(f"{name} must be #RRGGBB, got {value!r}")
        unknown = set(self.sources) - set(BRAND_FIELDS)
        if unknown:
            raise BrandIdentityError(
                f"sources names unknown brand fields: {sorted(unknown)}"
            )
        for level in self.sources.values():
            if not _LEVEL.fullmatch(level):
                raise BrandIdentityError(f"level {level!r} is not a stable code")
        object.__setattr__(self, "sources", MappingProxyType(dict(self.sources)))

    def source_of(self, name: str) -> str | None:
        return self.sources.get(name)


@dataclass(frozen=True, slots=True)
class BrandScope:
    """One place a brand can be held: a level and WHICH one (``reseller`` plus the
    reseller's id). Two resellers are different scopes; the level alone cannot
    tell them apart. ``scope_id`` is ``None`` only for a level that has exactly
    one place (``product``, ``kernel``, or the tenant itself)."""

    level: str
    scope_id: str | None = None

    def __post_init__(self) -> None:
        if not _LEVEL.fullmatch(self.level):
            raise BrandIdentityError(f"level {self.level!r} is not a stable code")
        if self.scope_id is not None and not self.scope_id.strip():
            raise BrandIdentityError("a scope id cannot be blank")


@dataclass(frozen=True, slots=True)
class LegalIdentity:
    """A legal name and address from ONE scope, always whole."""

    legal_name: str
    #: Display lines, top to bottom. The holder keeps the structured address and
    #: makes the lines in its own adapter.
    legal_address: tuple[str, ...]
    level: str
    version: int = 0
    scope_id: str | None = None

    def __post_init__(self) -> None:
        lines = tuple(
            line.strip()
            for line in (
                (self.legal_address,)
                if isinstance(self.legal_address, str)
                else self.legal_address
            )
            if line.strip()
        )
        object.__setattr__(self, "legal_address", lines)
        if not self.legal_name.strip() or not lines:
            raise BrandIdentityError(
                "a legal identity needs both a legal name and a legal address; "
                "one company's name is never paired with another's address"
            )
        if not _LEVEL.fullmatch(self.level):
            raise BrandIdentityError(f"level {self.level!r} is not a stable code")


@runtime_checkable
class BrandSource(Protocol):
    """What the kernel asks of whatever holds the brand."""

    def defaults(self) -> BrandIdentity:
        """The product default identity. No database: error pages and platform
        hosts use it."""
        ...

    def resolve(
        self,
        db: Session,
        tenant_id: UUID,
        scopes: Sequence[BrandScope] = (),
        as_of: datetime | None = None,
    ) -> BrandIdentity:
        """The identity for a tenant, narrowest of ``scopes`` first; each scope
        names its level AND which one. ``as_of``
        asks what was in force then (documents keep their identity)."""
        ...

    def legal_identity(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        scope: BrandScope,
        as_of: datetime | None = None,
    ) -> LegalIdentity | None:
        """The whole legal identity held AT that scope (level and which one), or
        ``None``. Never a mix of scopes."""
        ...


def validate_brand_source(source: object) -> BrandSource:
    """Fail the start if ``source`` does not answer the contract."""
    if not isinstance(source, BrandSource):
        raise BrandIdentityError(
            "ProductAssemblySpec.branding must provide defaults(), resolve() and "
            f"legal_identity(); got {type(source).__name__}"
        )
    defaults = source.defaults()
    if not isinstance(defaults, BrandIdentity):
        raise BrandIdentityError("BrandSource.defaults() must return a BrandIdentity")
    if not (defaults.display_name or "").strip():
        raise BrandIdentityError(
            "BrandSource.defaults() must carry a display name: a nameless product "
            "default would show a blank brand on error pages and platform hosts"
        )
    return source


def ignored_legacy_sources() -> list[str]:
    """Names (never values) of legacy brand inputs that are still present."""
    present = [name for name in _LEGACY_ENV_NAMES if os.getenv(name)]
    config = os.getenv("BRAND_CONFIG_PATH")
    path = os.path.join(config) if config else os.path.join(os.getcwd(), "brand.json")
    if os.path.exists(path):
        present.append("brand.json")
    return present


def log_ignored_legacy_sources() -> list[str]:
    present = ignored_legacy_sources()
    if present:
        logger.warning(
            "a brand source is set, so these legacy brand inputs are ignored: %s "
            "(the stored ui_branding setting is ignored too)",
            ", ".join(present),
        )
    return present


def asset_url(path: str, identity: BrandIdentity) -> str:
    """A versioned link: a new brand version is a new address, so no old logo
    lingers in a browser cache."""
    return f"{path}?v={identity.version}"


def identity_as_brand(
    identity: BrandIdentity, starter_defaults: Mapping[str, str]
) -> dict[str, Any]:
    """The dict templates read as ``brand``.

    The legacy keys keep their names so no template changes; a field no level
    supplied falls back to the kernel's neutral default. Asset links exist only
    when that asset is set.
    """
    brand: dict[str, Any] = dict(starter_defaults)
    pairs = {
        "name": identity.display_name,
        "tagline": identity.tagline,
        "primary_color": identity.primary_color,
        "accent_color": identity.accent_color,
        "support_email": identity.support_email,
        "app_url": identity.support_web,
    }
    for key, value in pairs.items():
        if value:
            brand[key] = value
    brand.setdefault("name", "")
    brand.setdefault("support_email", "")
    brand["product_name"] = identity.product_name or brand["name"]
    brand["support_phone"] = identity.support_phone or ""
    brand["sender_name"] = identity.sender_name or brand["name"]
    brand["sender_email"] = identity.sender_email or brand["support_email"]
    brand["version"] = identity.version
    brand["theme_url"] = asset_url(THEME_PATH, identity)
    brand["logo_url"] = asset_url(LOGO_PATH, identity) if identity.logo else ""
    brand["logo_dark_url"] = (
        asset_url(LOGO_DARK_PATH, identity) if identity.logo_dark else ""
    )
    brand["icon_url"] = asset_url(ICON_PATH, identity) if identity.icon else ""
    return brand


__all__ = [
    "BRAND_FIELDS",
    "ICON_PATH",
    "LEVEL_KERNEL",
    "LEVEL_PRODUCT",
    "LEVEL_RESELLER",
    "LEVEL_TENANT",
    "LOGO_DARK_PATH",
    "LOGO_PATH",
    "THEME_PATH",
    "BrandIdentity",
    "BrandIdentityError",
    "BrandSource",
    "LegalIdentity",
    "asset_url",
    "identity_as_brand",
    "ignored_legacy_sources",
    "log_ignored_legacy_sources",
    "validate_brand_source",
]
