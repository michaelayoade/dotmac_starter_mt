"""Lead forms: which form and connection an enquiry came by, what the form
handed over, and an administrator's matching of its fields to ours.

Revision ID: sa_0017_lead_forms
Revises: sa_0016_order_fulfilled
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0017_lead_forms"
down_revision = "sa_0016_order_fulfilled"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"
_ANSWERS = "lead_form_answers"
_MATCHES = "lead_field_matches"


def _columns() -> tuple[sa.Column[object], ...]:
    return (
        sa.Column("form_ref", sa.String(120)),
        sa.Column("form_name", sa.String(200)),
        sa.Column("connection_id", sa.Uuid()),
        sa.Column("connection_name", sa.String(200)),
        sa.Column("platform_campaign_ref", sa.String(120)),
    )


def _base(name: str) -> tuple[sa.schema.SchemaItem, ...]:
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{name}_tenant",
        ),
    )


def _guard(name: str, rights: str) -> None:
    where = f"{_SCHEMA}.{name}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT {rights} ON {where} TO app_user")


def upgrade() -> None:
    for column in _columns():
        op.add_column("lead_enquiries", column, schema=_SCHEMA)
    op.create_table(
        _ANSWERS,
        *_base(_ANSWERS),
        sa.Column("enquiry_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("sort", sa.String(30), nullable=False),
        sa.Column("field_name", sa.String(200), nullable=False),
        sa.Column("label", sa.String(500), nullable=False),
        sa.Column("said", sa.Text()),
        sa.Column("given", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("said_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["tenant_id", "enquiry_id"],
            [f"{_SCHEMA}.lead_enquiries.tenant_id", f"{_SCHEMA}.lead_enquiries.id"],
            ondelete="RESTRICT",
            name="fk_sales_lead_form_answers_enquiry",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "enquiry_id",
            "position",
            name="uq_sales_lead_form_answers_position",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        _MATCHES,
        *_base(_MATCHES),
        sa.Column("form_ref", sa.String(120), nullable=False, server_default=""),
        sa.Column("field_name", sa.String(200), nullable=False),
        sa.Column("ours", sa.String(30), nullable=False),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_sales_lead_field_matches_tenant_id"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "form_ref",
            "field_name",
            name="uq_sales_lead_field_matches_field",
        ),
        schema=_SCHEMA,
    )
    # what a form handed over is never changed
    _guard(_ANSWERS, "SELECT, INSERT")
    _guard(_MATCHES, "SELECT, INSERT, UPDATE, DELETE")


def downgrade() -> None:
    op.drop_table(_MATCHES, schema=_SCHEMA)
    op.drop_table(_ANSWERS, schema=_SCHEMA)
    for column in reversed(_columns()):
        op.drop_column("lead_enquiries", column.name, schema=_SCHEMA)
