"""Ratings: one store fed by many sources, in ``mod_surveys``.

Revision ID: sv_0002_ratings
Revises: sv_0001_surveys
Create Date: 2026-12-20

Every change to a released table is additive: new columns are empty-able or carry
a truthful server default, the one NOT NULL column that is relaxed (the old link
token) only loosens, and the status check only gains a value. A direct writer of
the released tables (an importer) keeps working unchanged.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "sv_0002_ratings"
down_revision = "sv_0001_surveys"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_surveys"
_INV = "survey_invitations"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)

    op.add_column(
        "surveys",
        sa.Column("purpose", sa.String(10), nullable=False, server_default="survey"),
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_surveys_purpose",
        "surveys",
        "purpose IN ('survey', 'rating')",
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_surveys_one_active_rating",
        "surveys",
        ["tenant_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("purpose = 'rating' AND status = 'active'"),
    )

    for column in (
        sa.Column("subject_type", sa.String(40), nullable=True),
        sa.Column("subject_id", sa.String(180), nullable=True),
        sa.Column("subject_label", sa.String(200), nullable=True),
        sa.Column("cycle_key", sa.String(120), nullable=True),
        sa.Column("customer_ref", sa.String(180), nullable=True),
        sa.Column("customer_label", sa.String(200), nullable=True),
        sa.Column("rated_kind", sa.String(40), nullable=True),
        sa.Column("rated_id", sa.String(180), nullable=True),
        sa.Column("rated_label", sa.String(200), nullable=True),
        sa.Column("team_id", sa.Uuid(), nullable=True),
        sa.Column("team_label", sa.String(200), nullable=True),
        sa.Column("asked_via", sa.String(30), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("token_digest", sa.CHAR(64), nullable=True),
        sa.Column("scale_at_ask", sa.SmallInteger(), nullable=True),
        sa.Column("positive_from_at_ask", sa.SmallInteger(), nullable=True),
    ):
        op.add_column(_INV, column, schema=_SCHEMA)
    op.alter_column(
        _INV, "token", existing_type=sa.String(80), nullable=True, schema=_SCHEMA
    )
    op.drop_constraint("ck_survey_invitations_status", _INV, schema=_SCHEMA)
    op.create_check_constraint(
        "ck_survey_invitations_status",
        _INV,
        "status IN ('pending', 'completed', 'expired', 'withdrawn')",
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_survey_invitations_subject_pair",
        _INV,
        "(subject_type IS NULL) = (subject_id IS NULL)",
        schema=_SCHEMA,
    )
    op.create_unique_constraint(
        "uq_survey_invitations_subject_cycle",
        _INV,
        ["tenant_id", "survey_id", "subject_type", "subject_id", "cycle_key"],
        schema=_SCHEMA,
    )
    op.create_unique_constraint(
        "uq_survey_invitations_token_digest",
        _INV,
        ["tenant_id", "token_digest"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_survey_invitations_tenant_subject",
        _INV,
        ["tenant_id", "subject_type", "subject_id"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_survey_invitations_tenant_finished",
        _INV,
        ["tenant_id", "finished_at"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_survey_invitations_tenant_due",
        _INV,
        ["tenant_id", "status", "expires_at"],
        schema=_SCHEMA,
    )

    op.add_column(
        "survey_responses",
        sa.Column("comment", sa.String(2000), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "survey_responses",
        sa.Column("submitted_by_kind", sa.String(16), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "survey_responses",
        sa.Column("submitted_via", sa.String(20), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "survey_responses",
        sa.Column("submitted_by", sa.String(180), nullable=True),
        schema=_SCHEMA,
    )

    op.create_table(
        "rating_settings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column(
            "scale", sa.SmallInteger(), nullable=False, server_default=sa.text("5")
        ),
        sa.Column(
            "positive_from",
            sa.SmallInteger(),
            nullable=False,
            server_default=sa.text("4"),
        ),
        sa.Column(
            "comment_allowed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column("expires_days", sa.Integer(), nullable=True),
        sa.Column(
            "subjects",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_rating_settings_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_rating_settings_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", name="uq_rating_settings_tenant"),
        sa.CheckConstraint(
            "scale >= 2 AND scale <= 5", name="ck_rating_settings_scale"
        ),
        sa.CheckConstraint(
            "positive_from >= 1 AND positive_from <= scale",
            name="ck_rating_settings_positive_from",
        ),
        sa.CheckConstraint(
            "expires_days IS NULL OR expires_days > 0",
            name="ck_rating_settings_expires_days",
        ),
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_surveys.rating_settings ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_surveys.rating_settings FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY rating_settings_tenant_isolation
            ON mod_surveys.rating_settings
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_surveys.rating_settings TO app_user;"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_surveys.rating_settings TO platform_api;"
    )


def downgrade() -> None:
    # Ratings exist only in this revision, and a downgrade must never be how
    # they are lost: refuse while any rating, request, rating survey or saved
    # rating setting exists. Remove them deliberately, with a decision, first.
    bind = op.get_bind()
    # Row security off, so a restricted owner gets an error instead of a false
    # "nothing is held" (forced row security would filter the counts to zero).
    bind.execute(sa.text("SELECT pg_catalog.set_config('row_security', 'off', true)"))
    held = bind.execute(
        sa.text(
            "SELECT "
            "(SELECT count(*) FROM mod_surveys.survey_invitations "
            " WHERE subject_type IS NOT NULL) AS requests, "
            "(SELECT count(*) FROM mod_surveys.surveys "
            " WHERE purpose = 'rating') AS surveys, "
            "(SELECT count(*) FROM mod_surveys.rating_settings) AS settings"
        )
    ).one()
    if any(held):
        raise RuntimeError(
            "refusing to downgrade sv_0002_ratings: it would delete "
            f"{held.requests} rating request(s), {held.surveys} rating survey(s) "
            f"and {held.settings} saved rating setting(s)"
        )
    op.drop_table("rating_settings", schema=_SCHEMA)
    for column in ("submitted_by", "submitted_via", "submitted_by_kind", "comment"):
        op.drop_column("survey_responses", column, schema=_SCHEMA)
    for name in (
        "ix_survey_invitations_tenant_due",
        "ix_survey_invitations_tenant_finished",
        "ix_survey_invitations_tenant_subject",
    ):
        op.drop_index(name, table_name=_INV, schema=_SCHEMA)
    op.drop_constraint("uq_survey_invitations_token_digest", _INV, schema=_SCHEMA)
    op.drop_constraint("uq_survey_invitations_subject_cycle", _INV, schema=_SCHEMA)
    op.drop_constraint("ck_survey_invitations_subject_pair", _INV, schema=_SCHEMA)
    op.drop_constraint("ck_survey_invitations_status", _INV, schema=_SCHEMA)
    op.create_check_constraint(
        "ck_survey_invitations_status",
        _INV,
        "status IN ('pending', 'completed', 'expired')",
        schema=_SCHEMA,
    )
    op.alter_column(
        _INV, "token", existing_type=sa.String(80), nullable=False, schema=_SCHEMA
    )
    for column in (
        "positive_from_at_ask",
        "scale_at_ask",
        "token_digest",
        "asked_at",
        "finished_at",
        "asked_via",
        "team_label",
        "team_id",
        "rated_label",
        "rated_id",
        "rated_kind",
        "customer_label",
        "customer_ref",
        "cycle_key",
        "subject_label",
        "subject_id",
        "subject_type",
    ):
        op.drop_column(_INV, column, schema=_SCHEMA)
    op.drop_index("uq_surveys_one_active_rating", table_name="surveys", schema=_SCHEMA)
    op.drop_constraint("ck_surveys_purpose", "surveys", schema=_SCHEMA)
    op.drop_column("surveys", "purpose", schema=_SCHEMA)
