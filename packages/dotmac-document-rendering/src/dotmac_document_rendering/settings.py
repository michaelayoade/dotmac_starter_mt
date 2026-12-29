"""The administrator's limits, with their defaults.

Declared with the module: its manifest imports this file, which registers the
specs, so an app that composes the module has them. The app passes its own
settings reader to :func:`pdf_policy`; this package reads no database.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

from dotmac_kernel.keeping_times import keeping_setting
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

from dotmac_document_rendering.assets import AssetPolicy
from dotmac_document_rendering.pdf import PdfPolicy

DOCUMENT_RENDERING_DOMAIN: Final = SettingDomain("document_rendering")


# key: (default, lowest, highest, label)
_LIMITS: Final[dict[str, tuple[int, int, int, str, str]]] = {
    "max_asset_bytes": (
        2097152,
        1024,
        10485760,
        "Largest asset (bytes)",
        "A larger image, font or style sheet is not loaded.",
    ),
    "max_combined_asset_bytes": (
        8388608,
        1024,
        52428800,
        "All assets (bytes)",
        "The most that one document may load in total.",
    ),
    "max_assets": (
        32,
        0,
        500,
        "Assets per document",
        "The most images, fonts and style sheets one document may load.",
    ),
    "max_pages": (
        200,
        1,
        2000,
        "Pages per document",
        "A longer document is refused.",
    ),
    "max_output_bytes": (
        16777216,
        65536,
        104857600,
        "Largest PDF (bytes)",
        "A larger result is refused.",
    ),
    "time_limit_seconds": (
        30,
        1,
        600,
        "Time limit (seconds)",
        "A document still being made after this is stopped.",
    ),
    "memory_limit_mb": (
        1024,
        256,
        8192,
        "Memory limit (MB)",
        "The memory the process that makes one document may use.",
    ),
    "max_concurrent_renders": (
        4,
        1,
        64,
        "Documents made at once",
        "The most documents one process makes at the same time.",
    ),
    "max_image_pixels": (
        25_000_000,
        1,
        200_000_000,
        "Pixels per image",
        "A larger image is not loaded.",
    ),
    "max_combined_image_pixels": (
        50_000_000,
        1,
        500_000_000,
        "Pixels in all images",
        "The most that one document's images may add up to.",
    ),
}


SPECS: Final[tuple[SettingSpec[Any], ...]] = (
    *(
        SettingSpec(
            domain=DOCUMENT_RENDERING_DOMAIN,
            key=key,
            value_type=SettingValueType.integer,
            default=default,
            min_value=lowest,
            max_value=highest,
            label=label,
            description=description,
        )
        for key, (default, lowest, highest, label, description) in _LIMITS.items()
    ),
)


KEEP_LETTERS_MONTHS: Final = keeping_setting(
    DOCUMENT_RENDERING_DOMAIN,
    "keep_letters_months",
    "Keep letters (months)",
    "Months after issue before a person may remove the file. 0: always.",
)
KEEPING_SPECS: Final = (KEEP_LETTERS_MONTHS,)

register_specs([*SPECS, *KEEPING_SPECS])


def pdf_policy(read: Callable[[str], Any]) -> PdfPolicy:
    """The policy in effect, from a reader of this module's setting keys."""
    return PdfPolicy(
        assets=AssetPolicy(
            max_asset_bytes=read("max_asset_bytes"),
            max_combined_bytes=read("max_combined_asset_bytes"),
            max_assets=read("max_assets"),
            max_image_pixels=read("max_image_pixels"),
            max_combined_image_pixels=read("max_combined_image_pixels"),
        ),
        max_pages=read("max_pages"),
        max_output_bytes=read("max_output_bytes"),
        time_limit_seconds=read("time_limit_seconds"),
        memory_limit_mb=read("memory_limit_mb"),
        max_concurrent_renders=read("max_concurrent_renders"),
    )


__all__ = [
    "DOCUMENT_RENDERING_DOMAIN",
    "KEEPING_SPECS",
    "KEEP_LETTERS_MONTHS",
    "SPECS",
    "pdf_policy",
]
