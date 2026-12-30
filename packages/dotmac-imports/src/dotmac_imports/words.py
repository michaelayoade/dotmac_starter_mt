"""The words of the imports settings page."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.web_surfaces import LocalizedText

GROUP_TITLE: Final = LocalizedText("imports.group_settings", "Imports")
PAGE_TITLE: Final = LocalizedText("imports.page_settings", "Imports")
LIMITS_TITLE: Final = LocalizedText("imports.section_limits", "Limits")
FILES_TITLE: Final = LocalizedText("imports.section_files", "Files")

#: What the change history calls this module's entries.
AUDIT_WORDS: Final = (
    LocalizedText("audit.imports.run.started", "Import started"),
    LocalizedText("audit.imports.run.cancelled", "Import cancelled"),
    LocalizedText("audit.imports.run.undone", "Import undone"),
    LocalizedText("audit.import_run", "Import"),
)

WORDS: Final = (GROUP_TITLE, PAGE_TITLE, LIMITS_TITLE, FILES_TITLE, *AUDIT_WORDS)
