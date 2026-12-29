"""The brand as the pages show it, and the checks of what is typed.

Pure of HTTP and of writing: `versions.py` saves and publishes. Every refusal
is a CODE turned into one of the declared words; nothing visible is typed here.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from dotmac_kernel.brand_identity import BrandScope
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_brand_profiles.brand_values import is_hex_colour
from dotmac_brand_profiles.models import BrandProfile, BrandProfileVersion

#: The tenant's own profile: the one place its brand lives. An internal identity
#: of the record, never shown.
PRIMARY_PROFILE_CODE = "tenant_brand"
TENANT_LEVEL = "tenant"
TENANT_SCOPE = BrandScope(TENANT_LEVEL)

MAX_ADDRESS_LINES = 6
MAX_ADDRESS_LINE_LENGTH = 120
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE = re.compile(r"^[0-9+()\-. ]+$")
#: The stored column sizes, enforced here so an overlong text is a field error.
TEXT_LIMITS: Mapping[str, int] = {
    "display_name": 160,
    "product_name": 160,
    "tagline": 255,
    "support_email": 255,
    "support_phone": 40,
    "support_url": 512,
    "tax_number": 80,
    "sender_name": 160,
    "sender_email": 255,
    "legal_name": 200,
    "reason": 500,
}
WEB_SCHEMES = frozenset({"http", "https"})

#: The page field for each stored file slot.
FILE_FIELDS: Mapping[str, str] = {
    "logo": "logo_file_ref",
    "logo_dark": "dark_logo_file_ref",
    "icon": "icon_file_ref",
}

ORGANISATION_TEXT = (
    "tax_number",
    "support_email",
    "support_phone",
    "support_url",
    "sender_name",
    "sender_email",
)
BRANDING_TEXT = ("display_name", "product_name", "tagline")
COLOUR_FIELDS = ("primary_hex", "accent_hex")
_FORM_NAME = {
    "primary_color": "primary_hex",
    "accent_color": "accent_hex",
}


@dataclass(frozen=True, slots=True)
class PageState:
    """The tenant's brand as the pages need it."""

    profile_id: UUID | None
    version: int
    status: str | None
    values: Mapping[str, Any]
    locks: tuple[str, ...]


def current_state(db: Session, tenant_id: UUID) -> PageState:
    head = db.execute(
        select(BrandProfile).where(
            BrandProfile.tenant_id == tenant_id,
            BrandProfile.scope_type == TENANT_LEVEL,
            BrandProfile.scope_id.is_(None),
            BrandProfile.profile_code == PRIMARY_PROFILE_CODE,
        )
    ).scalar_one_or_none()
    if head is None:
        return PageState(None, 0, None, {}, ())
    version = db.execute(
        select(BrandProfileVersion).where(
            BrandProfileVersion.profile_id == head.id,
            BrandProfileVersion.version == head.record_version,
        )
    ).scalar_one()
    values = {
        column.name: getattr(version, column.name)
        for column in BrandProfileVersion.__table__.columns
        if column.name not in {"id", "tenant_id", "profile_id", "started_at"}
    }
    return PageState(
        head.id,
        head.record_version,
        head.status,
        values,
        tuple(version.locked_fields or ()),
    )


def _clean(value: object) -> str:
    return str(value or "").strip()


def address_from_text(text: str) -> dict[str, str] | None:
    """Lines typed one per row become the structured address `line1..lineN`."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    return {f"line{i}": line for i, line in enumerate(lines, start=1)}


def address_text(address: object) -> str:
    if not isinstance(address, Mapping):
        return ""
    keys = sorted(address, key=lambda k: (not str(k).startswith("line"), str(k)))
    return "\n".join(str(address[k]) for k in keys if str(address[k]).strip())


def is_web_address(value: str) -> bool:
    """http or https with a host; anything `urlsplit` cannot read is refused."""
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 - raises for a bad port
    except ValueError:
        return False
    return parts.scheme.lower() in WEB_SCHEMES and bool(parts.hostname)


def _has_control(value: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in value)


def check_texts(form: Mapping[str, object]) -> tuple[dict[str, str], dict[str, object]]:
    """Field errors for the single-line texts: length, no line breaks, and the
    scheme or shape each field allows. Returns (errors, placeholder detail)."""
    errors: dict[str, str] = {}
    detail: dict[str, object] = {}
    for name, limit in TEXT_LIMITS.items():
        if name not in form:
            continue
        value = _clean(form.get(name))
        if not value:
            continue
        if _has_control(value):
            errors[name] = "single_line"
        elif len(value) > limit:
            errors[name] = "too_long"
            detail["max"] = limit
        elif name in ("support_email", "sender_email") and not _EMAIL.fullmatch(value):
            errors[name] = "email_invalid"
        elif name == "support_phone" and not _PHONE.fullmatch(value):
            errors[name] = "phone_invalid"
        elif name == "support_url":
            if not is_web_address(value):
                errors[name] = "url_invalid"
    return errors, detail


def check_colours(form: Mapping[str, object]) -> dict[str, str]:
    """Colour errors by field. Only `#RRGGBB` is accepted."""
    errors: dict[str, str] = {}
    given = {name: _clean(form.get(name)) for name in COLOUR_FIELDS}
    for name, value in given.items():
        if value and not is_hex_colour(value):
            errors[name] = "color_invalid"
    if given["accent_hex"] and not given["primary_hex"] and not errors:
        errors["primary_hex"] = "color_invalid"
    return errors


__all__ = [
    "FILE_FIELDS",
    "PRIMARY_PROFILE_CODE",
    "TENANT_SCOPE",
    "PageState",
    "address_from_text",
    "address_text",
    "check_colours",
    "check_texts",
    "current_state",
]


#: The values each page shows, in page order, for the settings overview. A file
#: slot is listed by its stored reference only (never a picture's bytes).
_COLUMN_OF = {form: column for column, form in _FORM_NAME.items()}
OVERVIEW_FIELDS: Mapping[str, tuple[str, ...]] = {
    "organisation": ("legal_name", "legal_address", *ORGANISATION_TEXT),
    "branding": ("display_name", "product_name", "tagline", *COLOUR_FIELDS),
}


def overview_rows(
    db: Session, tenant_id: UUID, words: Mapping[str, str], page: str
) -> list[tuple[str, str, str]]:
    """``(label, value, source)`` for each value of a page: a saved value is the
    company's own; a blank one is the default."""
    values = current_state(db, tenant_id).values
    out = []
    for name in OVERVIEW_FIELDS[page]:
        stored = values.get(_COLUMN_OF.get(name, name))
        value = "" if stored is None else str(stored).strip()
        out.append((words.get(name, name), value, "company" if value else "default"))
    return out
