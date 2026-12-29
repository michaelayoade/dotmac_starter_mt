"""sv_0004_sealed_link: a survey link is no longer stored readable.

Each stored link gets its digest, by which it is looked up, and is sealed with
the app's key. Without a key nothing happens.

Revision ID: sv_0004_sealed_link
Revises: sv_0003_record_removal
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from dotmac_kernel.record_secrets import seal_column, unseal_column

from alembic import op

revision = "sv_0004_sealed_link"
down_revision = "sv_0003_record_removal"
branch_labels = None

_SCHEMA = "mod_surveys"
_INV = "survey_invitations"
_TABLE = f"{_SCHEMA}.{_INV}"
REQUIRES = ("app_key_guard.v1",)

depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    bind = op.get_bind()
    tenants = bind.execute(sa.text("SELECT id FROM public.tenants")).all()
    scope = sa.text("SELECT set_config('app.current_tenant', :t, true)")
    for (tenant,) in tenants:
        bind.execute(scope, {"t": str(tenant)})
        bind.execute(
            sa.text(
                "UPDATE mod_surveys.survey_invitations SET token_digest = "
                "encode(sha256(convert_to(token, 'UTF8')), 'hex') "
                "WHERE tenant_id = :t AND token IS NOT NULL "
                "AND token_digest IS NULL"
            ),
            {"t": tenant},
        )
    bind.execute(scope, {"t": ""})
    op.drop_constraint("uq_survey_invitations_tenant_token", _INV, schema=_SCHEMA)
    op.drop_constraint("ck_survey_invitations_token_not_blank", _INV, schema=_SCHEMA)
    seal_column(bind, _TABLE, "token", "token_secret_sealed")


def downgrade() -> None:
    unseal_column(op.get_bind(), _TABLE, "token_secret_sealed", "token")
    op.create_unique_constraint(
        "uq_survey_invitations_tenant_token",
        _INV,
        ["tenant_id", "token"],
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_survey_invitations_token_not_blank",
        _INV,
        "length(trim(token)) > 0",
        schema=_SCHEMA,
    )
