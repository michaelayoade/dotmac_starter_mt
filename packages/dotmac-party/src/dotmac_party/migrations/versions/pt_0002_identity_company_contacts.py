"""Identity details, company contacts, merges, openers, and value changes.

Revision ID: pt_0002_identity_contacts
Revises: pt_0001_party_context
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pt_0002_identity_contacts"
down_revision = "pt_0001_party_context"
branch_labels = None

REQUIRES = ("tenant_audit_log.v1", "tenant_settings.v1", "app_key_guard.v1")
#: Only the need the others come before: named twice, Alembic takes a head away
#: that isn't there (D-2606, scripts/step_heads.py). All are asked for below.
depends_on = resolve_depends_on(("app_key_guard.v1",))

_SCHEMA = "mod_party"


def _record(table: str, *items: sa.schema.SchemaItem) -> None:
    op.create_table(
        table,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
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
        *items,
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{table}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{table}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same});"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user;")


def _party(table: str, column: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        ["public.parties.tenant_id", "public.parties.id"],
        ondelete="RESTRICT",
        name=f"fk_{table}_{column}",
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)

    for column in (
        sa.Column("value_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("value_changed_by", sa.Uuid(), nullable=True),
    ):
        op.add_column("party_contact_points", column, schema=_SCHEMA)

    _record(
        "party_identity",
        sa.Column("party_id", sa.Uuid(), nullable=False),
        sa.Column("date_of_birth", sa.Date(), nullable=True),
        sa.Column("gender", sa.String(16), nullable=True),
        sa.Column("tax_number", sa.String(80), nullable=True),
        sa.Column("website", sa.String(255), nullable=True),
        sa.Column("identity_number_secret_sealed", sa.Text(), nullable=True),
        sa.Column("number_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consent_how", sa.String(200), nullable=True),
        sa.Column("consent_recorded_by", sa.Uuid(), nullable=True),
        _party("party_identity", "party_id"),
        sa.UniqueConstraint("tenant_id", "party_id", name="uq_party_identity_party"),
    )
    op.execute(
        "CREATE TRIGGER app_key_guard_identity_number_secret_sealed "
        "BEFORE INSERT OR UPDATE ON mod_party.party_identity FOR EACH ROW "
        "EXECUTE FUNCTION public.app_key_guard('identity_number_secret_sealed');"
    )

    _record(
        "company_contacts",
        sa.Column("company_party_id", sa.Uuid(), nullable=False),
        sa.Column("person_party_id", sa.Uuid(), nullable=False),
        sa.Column("role_or_function", sa.String(120), nullable=True),
        sa.Column("emergency", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        _party("company_contacts", "company_party_id"),
        _party("company_contacts", "person_party_id"),
    )
    for name, column in (
        ("ix_company_contacts_company", "company_party_id"),
        ("ix_company_contacts_person", "person_party_id"),
    ):
        op.create_index(name, "company_contacts", ["tenant_id", column], schema=_SCHEMA)

    _record(
        "party_merges",
        sa.Column("kept_party_id", sa.Uuid(), nullable=False),
        sa.Column("merged_party_id", sa.Uuid(), nullable=False),
        sa.Column("merged_by", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        _party("party_merges", "kept_party_id"),
        _party("party_merges", "merged_party_id"),
        sa.UniqueConstraint(
            "tenant_id", "merged_party_id", name="uq_party_merges_once"
        ),
    )
    # history: nobody changes or removes a merge
    op.execute("REVOKE UPDATE, DELETE ON mod_party.party_merges FROM app_user;")

    _record(
        "party_openers",
        sa.Column("code", sa.String(80), nullable=False),
        sa.Column("schema_name", sa.String(63), nullable=False),
        sa.Column("table_name", sa.String(63), nullable=False),
        sa.Column("party_column", sa.String(63), nullable=False),
        sa.Column("state_column", sa.String(63), nullable=False),
        sa.Column("ended", sa.String(200), nullable=False),
        sa.Column("change_right", sa.String(120), nullable=False),
        sa.UniqueConstraint("tenant_id", "code", name="uq_party_openers_code"),
    )


def downgrade() -> None:
    for table in (
        "party_openers",
        "party_merges",
        "company_contacts",
        "party_identity",
    ):
        op.drop_table(table, schema=_SCHEMA)
    for column in ("value_changed_by", "value_changed_at"):
        op.drop_column("party_contact_points", column, schema=_SCHEMA)
