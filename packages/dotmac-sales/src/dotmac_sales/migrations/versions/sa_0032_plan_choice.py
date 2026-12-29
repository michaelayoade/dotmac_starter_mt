"""A visitor's choice of a plan is kept on the enquiry until a job accepts it,
and an order that came that way says after how many days it ends unpaid.

Revision ID: sa_0032_plan_choice
Revises: sa_0033_order_account
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0032_plan_choice"
down_revision = "sa_0033_order_account"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"
_ENQUIRY = (
    ("choice_value", sa.String(300)),
    ("choice_version_id", sa.Uuid()),
    ("choice_at", sa.DateTime(timezone=True)),
    ("choice_quote_id", sa.Uuid()),
    ("choice_outcome", sa.String(30)),
    ("choice_reason", sa.String(60)),
)


def upgrade() -> None:
    for name, type_ in _ENQUIRY:
        op.add_column(
            "lead_enquiries", sa.Column(name, type_, nullable=True), schema=_SCHEMA
        )
    op.add_column(
        "sales_orders",
        sa.Column("choice_unpaid_days", sa.Integer(), nullable=True),
        schema=_SCHEMA,
    )
    for column in (
        sa.Column("choice_account_id", sa.Uuid(), nullable=True),
        sa.Column("choice_account_looked_at", sa.DateTime(timezone=True)),
        sa.Column("choice_ended_seen_at", sa.DateTime(timezone=True)),
    ):
        op.add_column("sales_orders", column, schema=_SCHEMA)
    columns = ", ".join(name for name, _ in _ENQUIRY)
    op.execute(f"GRANT UPDATE ({columns}) ON {_SCHEMA}.lead_enquiries TO app_user")
    op.execute(
        "GRANT UPDATE (choice_unpaid_days, choice_account_id, "
        "choice_account_looked_at, choice_ended_seen_at) "
        f"ON {_SCHEMA}.sales_orders TO app_user"
    )
    op.create_index(
        "ix_sales_lead_enquiries_choice",
        "lead_enquiries",
        ["tenant_id", "choice_outcome", "choice_at"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_sales_lead_enquiries_choice", table_name="lead_enquiries", schema=_SCHEMA
    )
    # the rights on the columns go with them
    for name in (
        "choice_ended_seen_at",
        "choice_account_looked_at",
        "choice_account_id",
    ):
        op.drop_column("sales_orders", name, schema=_SCHEMA)
    op.drop_column("sales_orders", "choice_unpaid_days", schema=_SCHEMA)
    for name, _ in reversed(_ENQUIRY):
        op.drop_column("lead_enquiries", name, schema=_SCHEMA)
