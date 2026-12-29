"""Settings pages for the reference product's own settings.

The `audit` and `custom_fields` settings are registered by this product's
features, not by an installed module, so their pages are declared here (and only
here): a product that does not register them composes no page for them. Nothing
else lives in this module.
"""

from __future__ import annotations

from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.settings_pages import (
    SettingsExempt,
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText

OWNER = "reference_settings"
_READ = "settings_admin.read"
_MANAGE = "settings_admin.manage"

_WORDS = {
    "page_records": "Records",
    "group_records": "Records",
    "section_custom_fields": "Custom fields",
    "field_custom_fields_max_per_entity": "Most custom fields per record type",
}


def _word(name: str) -> LocalizedText:
    return LocalizedText(f"{OWNER}.{name}", _WORDS[name])


module = ModuleManifest(
    code=OWNER,
    version="0.0.0",
    # the only page of these settings: left out, the start is refused
    stays_on="the pages of extra fields",
    settings_pages=(
        SettingsPageSpec(
            code="reference.records",
            title=_word("page_records"),
            group="records",
            order=10,
            fields=(
                SettingsField(
                    "custom_fields",
                    "max_per_entity",
                    "number",
                    shown="common",
                    section="custom_fields",
                ),
            ),
            sections=(
                SettingsSection("custom_fields", _word("section_custom_fields")),
            ),
            search=("custom fields",),
            read=_READ,
            manage=_MANAGE,
        ),
    ),
    settings_groups=(
        SettingsGroup("records", _word("group_records"), order=70),
    ),
    settings_exempt=(SettingsExempt("wording", f"{OWNER}.words", "words_page"),),
    words=tuple(_word(name) for name in _WORDS),
    core=False,
)
