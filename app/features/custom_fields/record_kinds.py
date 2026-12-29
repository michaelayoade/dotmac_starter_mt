"""The definition of an own field's definition: what it is and how it ends."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    existing,
    flag,
    kept,
    kind,
    none,
    text,
    unlisted,
)

from app.features.custom_fields.models import CustomFieldDefinition

# No change history, as today.
audited(record=False)(CustomFieldDefinition)
existing(
    CustomFieldDefinition,
    kind(
        "custom_field",
        "Own field",
        read="custom_fields.manage",
        change="custom_fields.manage",
        lifecycle=none("It is switched off and on again."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="field_name",
        ends=kept("A field is switched off, never removed: values refer to it."),
        made_note="The application's own page for added fields makes it.",
    ),
    field_name=text("Name", 100),
    is_active=flag("Active", True),
)
unlisted(CustomFieldDefinition, "its own pages show it")
