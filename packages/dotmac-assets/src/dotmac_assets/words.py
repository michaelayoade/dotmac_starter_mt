"""The words of the assets module's own pages."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.web_surfaces import LocalizedText

GROUP_TITLE: Final = LocalizedText("assets.group_settings", "Assets")
PAGE_TITLE: Final = LocalizedText("assets.page_settings", "Assets")
WRITE_OFF_TITLE: Final = LocalizedText("assets.section_write_off", "Write-off")

DISPOSAL_TITLE: Final = LocalizedText("assets.section_disposal", "Disposals")

VEHICLE_TITLE: Final = LocalizedText("assets.section_vehicles", "Vehicles")

WORDS: Final = (
    GROUP_TITLE,
    PAGE_TITLE,
    WRITE_OFF_TITLE,
    DISPOSAL_TITLE,
    VEHICLE_TITLE,
)
