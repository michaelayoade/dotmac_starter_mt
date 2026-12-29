"""What a caller supplies, and the two things this module refuses to become.

## `ProfileFields` is a typed value, not a `**kwargs` dict

Every field is optional and every field is named. A `dict[str, Any]` would let a
caller write `primary_color` (Sub's spelling) into a module that stores
`primary_hex`, and the value would land in no column at all — silently, because
`setattr` on an ORM row with an unknown name is a Python attribute, not an error.

Naming them also makes the LOCK list checkable: `LOCKABLE_FIELDS` and this
dataclass's fields are asserted equal, so a field added to one and not the other
fails the build rather than becoming unlockable.

## Two things this module is not

**It is not a design system.** `dotmac-ui` owns the tokens, the ramp generation,
the accessibility clamping and the CSS. This module holds two hex values and
hands them over. There is no CSS column, no token map and no colour parser here
(ADR-0006 D8, U1).

**It is not a file store.** `dotmac-files` owns bytes (ADR-0022). The logo,
dark-logo and icon columns hold opaque references this module never dereferences
— it does not know whether a file exists, and it must not, because a brand
profile has to stay readable after a file is purged.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

# ── Errors ──────────────────────────────────────────────────────────────────


class BrandProfileError(ValueError):
    """Base: this brand profile cannot be written or resolved as asked."""


class ProfileRefusedError(BrandProfileError):
    """The profile is missing, or not in a state this command accepts."""


class UnknownLockedFieldError(BrandProfileError):
    """A lock names a field that does not participate in precedence.

    Fail loudly rather than ignoring it. A lock nothing honours is worse than no
    lock: an operator who pinned `legal_name` and saw the call succeed will
    believe it is pinned, and a reseller will change it anyway.
    """

    def __init__(self, fields: tuple[str, ...]) -> None:
        self.fields = fields
        super().__init__(
            f"cannot lock {', '.join(repr(field) for field in fields)}; only "
            "fields that participate in precedence can be pinned, and a lock "
            "nothing honours is worse than no lock"
        )


class StaleVersionError(BrandProfileError):
    """The save was made from a version that is no longer the current one.

    A second tab, or another person, saved first. The caller keeps its own text
    and shows the current version number so the person can decide.
    """

    def __init__(self, *, expected: int | None, current: int) -> None:
        self.expected = expected
        self.current = current
        super().__init__(
            f"saved from version {expected}, but the current version is {current}"
        )


class LockedFieldError(BrandProfileError):
    """A broader level has locked this field, so this level cannot supply it.

    Names the level that holds the lock (the broadest, when several do).
    """

    def __init__(self, *, field: str, level: str) -> None:
        self.field = field
        self.level = level
        super().__init__(f"{field!r} is locked by level {level!r}")


class HostBindingRefusedError(BrandProfileError):
    """A host cannot be bound as asked."""


# ── Inbound values ──────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ProfileFields:
    """Everything a caller may set on a brand profile, on either plane.

    All optional: an upsert supplies what changed. `as_dict()` drops the
    unset ones, so `None` means "leave alone" rather than "clear" — which is the
    behaviour an admin form that posts one section needs, and the opposite of
    what a naive `setattr` loop over every attribute would do.
    """

    display_name: str | None = None
    product_name: str | None = None

    #: Legal identity — ADR-0006 § 3 keeps this separate from display brand, and
    #: `IDENTITY_FIELDS` is the set a higher layer typically pins.
    legal_name: str | None = None
    legal_address: dict[str, Any] | None = None
    tax_number: str | None = None

    #: Two colours. Validated by `dotmac_ui.BrandOverride` when the resolved
    #: brand is rendered, not here — a second parser would eventually accept
    #: something the first refuses.
    primary_hex: str | None = None
    accent_hex: str | None = None

    #: Opaque `dotmac-files` references. Never dereferenced (ADR-0022).
    logo_file_ref: str | None = None
    dark_logo_file_ref: str | None = None
    icon_file_ref: str | None = None

    support_email: str | None = None
    support_phone: str | None = None
    support_url: str | None = None

    #: Sender PRESENTATION. Whether the address may send is the Integrator's
    #: connector configuration; whether it should be contacted is
    #: `dotmac_kernel.consent`'s.
    sender_email: str | None = None
    sender_name: str | None = None

    #: An open registered vocabulary (ADR-0008), never an enum: a product names
    #: its own facets.
    enabled_surfaces: list[str] | None = None

    default_locale: str | None = None
    default_timezone: str | None = None

    #: Names a mobile build profile. Holds no build input, no certificate and no
    #: key — native brands are separate SIGNED BUILDS from shared source, and the
    #: signing material lives in the build pipeline's own secret store.
    mobile_build_profile_ref: str | None = None

    #: Customer-visible copy; None leaves the stored override unchanged.
    tagline: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """The set fields only. `None` means "leave alone", never "clear"."""
        return {
            field: value for field, value in asdict(self).items() if value is not None
        }


@dataclass(frozen=True, slots=True)
class LegalValues:
    """A whole legal identity held AT one level: never a mix of levels."""

    legal_name: str
    legal_address: dict[str, Any]
    level: str
    version: int
    tax_number: str = ""


@runtime_checkable
class BrandFiles(Protocol):
    """What Brand Profiles needs from a file store, and nothing more (design 10).

    `dotmac-files` provides a class that fits (its `DeclaredFileStore`); the app
    passes one to the other on one line, and this module imports neither side.
    Upload is two steps: `save` stores the checked bytes and records the file
    row, returning the reference the next brand version will hold. The bytes are
    stored first, outside any database transaction; an unused file is cleared by
    the existing orphan check. A read is two steps too: `read_target` (database)
    then `read_checked` (storage), each refusing a reference that is not this
    scope's. `scope` is the store's own tenant scope object; it is opaque here.
    """

    def save(
        self,
        db: Any,
        *,
        scope: Any,
        filename: str,
        media_type: str,
        chunks: Iterable[bytes],
        max_bytes: int | None = None,
    ) -> UUID: ...

    def read_target(self, db: Any, *, scope: Any, file_ref: str | UUID) -> Any: ...

    def read_checked(self, *, scope: Any, target: Any) -> Any: ...


__all__ = [
    "BrandFiles",
    "BrandProfileError",
    "HostBindingRefusedError",
    "LegalValues",
    "LockedFieldError",
    "ProfileFields",
    "ProfileRefusedError",
    "StaleVersionError",
    "UnknownLockedFieldError",
]
