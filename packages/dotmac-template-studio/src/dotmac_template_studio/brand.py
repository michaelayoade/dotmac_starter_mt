"""Brand variables taken from the tenant's brand settings.

An assembly that has no brand source of its own composes this one::

    layout.configure_brand(settings_brand())

A layout may then use `{brand_name}`, `{brand_tagline}`, `{brand_logo_url}`,
`{brand_primary_color}` and `{brand_accent_color}`.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_template_studio.layout import BrandSpec

_KEYS = ("name", "tagline", "logo_url", "primary_color", "accent_color")


def _resolve(db: Any, tenant_id: UUID) -> dict[str, str]:
    from dotmac_kernel.branding import load_branding

    stored = load_branding(db, tenant_id)
    values = {f"brand_{key}": str(stored.get(key) or "") for key in _KEYS}
    # A relative logo address means nothing to a recipient: leave it out.
    if not values["brand_logo_url"].startswith(("https://", "http://")):
        values["brand_logo_url"] = ""
    return {name: value for name, value in values.items() if value}


def settings_brand() -> BrandSpec:
    return BrandSpec(
        variables=tuple(f"brand_{key}" for key in _KEYS),
        resolver=_resolve,
        url=("brand_logo_url",),
        optional=tuple(f"brand_{key}" for key in _KEYS if key != "name"),
    )


__all__ = ["settings_brand"]
