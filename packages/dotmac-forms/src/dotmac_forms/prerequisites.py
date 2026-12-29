"""What a module's step needs to put its questions in the shared questionnaire.

The application binds ``questionnaires.v1`` to ``fm_0001_forms``.
"""

from __future__ import annotations

from typing import Final

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import register_verifier
from dotmac_kernel.prerequisites import PrerequisiteSpec, register_prerequisites
from sqlalchemy.engine import Connection

QUESTIONNAIRES_V1: Final = PrerequisiteSpec(
    name="questionnaires.v1",
    summary=(
        "mod_forms.forms, form_versions, form_sections, form_fields and "
        "form_field_options, as a published questionnaire is kept in them."
    ),
    owner="forms",
)
_NEEDED: Final[dict[str, set[str]]] = {
    "forms": {"id", "tenant_id", "name"},
    "form_versions": {"id", "tenant_id", "form_id", "version_number"},
    "form_sections": {"id", "tenant_id", "version_id", "key"},
    "form_fields": {"id", "tenant_id", "version_id", "section_id"},
    "form_field_options": {"id", "tenant_id", "field_id", "value"},
}


def verify_questionnaires(bind: Connection) -> None:
    if bind.dialect.name != "postgresql":
        return
    inspector = sa.inspect(bind)
    for table, needed in _NEEDED.items():
        held = (
            {one["name"] for one in inspector.get_columns(table, schema="mod_forms")}
            if inspector.has_table(table, schema="mod_forms")
            else set()
        )
        if missing := sorted(needed - held):
            raise RuntimeError(
                f"questionnaires.v1: mod_forms.{table} is without " + ", ".join(missing)
            )


register_prerequisites([QUESTIONNAIRES_V1])
register_verifier(QUESTIONNAIRES_V1.name, verify_questionnaires)

__all__ = ["QUESTIONNAIRES_V1", "verify_questionnaires"]
