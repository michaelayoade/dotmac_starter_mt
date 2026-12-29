"""The campaign over mailings and adverts: its record, team and linked adverts;
a mailing may be part of one.

Revision ID: ca_0008_marketing
Revises: ca_0007_person_dates
"""

import sqlalchemy as sa

from alembic import op

revision = "ca_0008_marketing"
down_revision = "ca_0007_person_dates"
branch_labels = None
depends_on = None

_SCHEMA = "mod_campaigns"
_SAME = "tenant_id = public.app_current_tenant_id()"


def _base(table: str) -> tuple[object, ...]:
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                name,
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            )
            for name in ("created_at", "updated_at")
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{table}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
    )


def _person(table: str, column: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        ["public.parties.tenant_id", "public.parties.id"],
        ondelete="RESTRICT",
        name=f"fk_{table}_{column}",
    )


def _of_campaign(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "marketing_campaign_id"],
        [
            f"{_SCHEMA}.marketing_campaigns.tenant_id",
            f"{_SCHEMA}.marketing_campaigns.id",
        ],
        ondelete="RESTRICT",
        name=f"fk_{table}_marketing_campaign_id",
    )


def upgrade() -> None:
    op.create_table(
        "marketing_campaigns",
        *_base("marketing_campaigns"),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("goal", sa.String(500)),
        sa.Column("target_number", sa.Integer()),
        sa.Column("budget_currency", sa.String(3)),
        sa.Column("budget_amount", sa.Numeric(20, 6)),
        sa.Column("starts_on", sa.Date()),
        sa.Column("ends_on", sa.Date()),
        sa.Column("owner_id", sa.Uuid()),
        sa.Column("status", sa.String(9), nullable=False, server_default="draft"),
        _person("marketing_campaigns", "owner_id"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_marketing_campaigns_code"),
        sa.CheckConstraint(
            "status IN ('draft', 'active', 'paused', 'completed', 'cancelled')",
            name="ck_marketing_campaigns_status",
        ),
        sa.CheckConstraint(
            "target_number >= 0", name="ck_marketing_campaigns_target_number"
        ),
        sa.CheckConstraint(
            "budget_currency ~ '^[A-Z]{3}$'",
            name="ck_marketing_campaigns_budget_currency",
        ),
        sa.CheckConstraint(
            "budget_amount IS NULL OR budget_currency IS NOT NULL",
            name="ck_marketing_campaigns_budget_amount",
        ),
        sa.CheckConstraint(
            "ends_on IS NULL OR starts_on IS NULL OR ends_on >= starts_on",
            name="ck_marketing_campaigns_dates",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "marketing_campaign_members",
        *_base("marketing_campaign_members"),
        sa.Column("marketing_campaign_id", sa.Uuid(), nullable=False),
        sa.Column("member_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(120), nullable=False),
        _of_campaign("marketing_campaign_members"),
        _person("marketing_campaign_members", "member_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "marketing_campaign_id",
            "member_id",
            name="uq_marketing_campaign_members_one",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "marketing_campaign_adverts",
        *_base("marketing_campaign_adverts"),
        sa.Column("marketing_campaign_id", sa.Uuid(), nullable=False),
        sa.Column("source_system", sa.String(255), nullable=False),
        sa.Column("account_ref", sa.String(255), nullable=False),
        sa.Column("advert_ref", sa.String(255), nullable=False),
        sa.Column("name", sa.String(500), nullable=False),
        sa.Column("matched", sa.String(7), nullable=False),
        _of_campaign("marketing_campaign_adverts"),
        sa.UniqueConstraint(
            "tenant_id",
            "source_system",
            "account_ref",
            "advert_ref",
            name="uq_marketing_campaign_adverts_one",
        ),
        sa.CheckConstraint(
            "matched IN ('by_hand', 'by_code')",
            name="ck_marketing_campaign_adverts_matched",
        ),
        schema=_SCHEMA,
    )
    for table, column in (
        ("marketing_campaigns", "owner_id"),
        ("marketing_campaign_members", "marketing_campaign_id"),
        ("marketing_campaign_members", "member_id"),
        ("marketing_campaign_adverts", "marketing_campaign_id"),
    ):
        op.create_index(
            f"ix_{table}_{column}", table, ["tenant_id", column], schema=_SCHEMA
        )
    op.execute(
        "ALTER TABLE mod_campaigns.marketing_campaigns ENABLE ROW LEVEL SECURITY"
    )
    op.execute("ALTER TABLE mod_campaigns.marketing_campaigns FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY marketing_campaigns_tenant_isolation "
        f"ON mod_campaigns.marketing_campaigns USING ({_SAME}) WITH CHECK ({_SAME})"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_campaigns.marketing_campaigns TO app_user"
    )
    op.execute(
        "ALTER TABLE mod_campaigns.marketing_campaign_members ENABLE ROW LEVEL SECURITY"
    )
    op.execute(
        "ALTER TABLE mod_campaigns.marketing_campaign_members FORCE ROW LEVEL SECURITY"
    )
    op.execute(
        "CREATE POLICY marketing_campaign_members_tenant_isolation "
        "ON mod_campaigns.marketing_campaign_members "
        f"USING ({_SAME}) WITH CHECK ({_SAME})"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE "
        "ON mod_campaigns.marketing_campaign_members TO app_user"
    )
    op.execute(
        "ALTER TABLE mod_campaigns.marketing_campaign_adverts ENABLE ROW LEVEL SECURITY"
    )
    op.execute(
        "ALTER TABLE mod_campaigns.marketing_campaign_adverts FORCE ROW LEVEL SECURITY"
    )
    op.execute(
        "CREATE POLICY marketing_campaign_adverts_tenant_isolation "
        "ON mod_campaigns.marketing_campaign_adverts "
        f"USING ({_SAME}) WITH CHECK ({_SAME})"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE "
        "ON mod_campaigns.marketing_campaign_adverts TO app_user"
    )
    op.add_column(
        "campaigns", sa.Column("marketing_campaign_id", sa.Uuid()), schema=_SCHEMA
    )
    op.create_foreign_key(
        "fk_campaigns_marketing_campaign",
        "campaigns",
        "marketing_campaigns",
        ["tenant_id", "marketing_campaign_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
    )
    op.create_index(
        "ix_campaigns_tenant_marketing",
        "campaigns",
        ["tenant_id", "marketing_campaign_id"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("ix_campaigns_tenant_marketing", "campaigns", schema=_SCHEMA)
    op.drop_constraint("fk_campaigns_marketing_campaign", "campaigns", schema=_SCHEMA)
    op.drop_column("campaigns", "marketing_campaign_id", schema=_SCHEMA)
    op.drop_table("marketing_campaign_adverts", schema=_SCHEMA)
    op.drop_table("marketing_campaign_members", schema=_SCHEMA)
    op.drop_table("marketing_campaigns", schema=_SCHEMA)
