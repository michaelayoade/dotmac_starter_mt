"""Surveys' questions go into the shared questionnaire.

Every survey that has been published gets a published version in Forms, and its
answers say that version. The survey's own column is left as it is.

Revision ID: sv_0007_shared_questionnaire
Revises: sv_0006_send_when
"""

from __future__ import annotations

from datetime import UTC, datetime

import sqlalchemy as sa
from dotmac_forms import QUESTIONNAIRES_V1
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from dotmac_surveys.questionnaire import publish
from sqlalchemy.orm import Session

from alembic import op

revision = "sv_0007_shared_questionnaire"
down_revision = "sv_0006_send_when"
branch_labels = None

REQUIRES = (QUESTIONNAIRES_V1.name,)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_surveys"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for table in ("surveys", "survey_responses"):
        op.add_column(
            table,
            sa.Column("form_version_id", sa.Uuid(), nullable=True),
            schema=_SCHEMA,
        )
    bind = op.get_bind()
    db = Session(bind=bind)
    company = sa.text("SELECT set_config('app.current_tenant', :t, true)")
    published = sa.text(
        f"SELECT id, name, questions FROM {_SCHEMA}.surveys "
        "WHERE tenant_id = :t AND purpose = 'survey' AND status <> 'draft'"
    ).columns(id=sa.Uuid(), name=sa.String(), questions=sa.JSON())
    # Row security hides every row unless a company is named.
    for (tenant,) in bind.execute(sa.text("SELECT id FROM public.tenants")).all():
        bind.execute(company, {"t": str(tenant)})
        for survey in bind.execute(published, {"t": tenant}).all():
            if not survey.questions:
                continue
            version = publish(
                db,
                tenant_id=tenant,
                survey_id=survey.id,
                name=survey.name,
                rows=survey.questions,
                now=datetime.now(UTC),
            )
            db.flush()
            for table, column in (("surveys", "id"), ("survey_responses", "survey_id")):
                bind.execute(
                    sa.text(
                        f"UPDATE {_SCHEMA}.{table} SET form_version_id = :v "
                        f"WHERE tenant_id = :t AND {column} = :s"
                    ),
                    {"v": version, "t": tenant, "s": survey.id},
                )
    bind.execute(company, {"t": ""})


def downgrade() -> None:
    # What was published in Forms stays; only the pointers go.
    for table in ("survey_responses", "surveys"):
        op.drop_column(table, "form_version_id", schema=_SCHEMA)
