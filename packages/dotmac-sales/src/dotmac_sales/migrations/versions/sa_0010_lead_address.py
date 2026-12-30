"""The address a lead gave, what coverage answered, and whether they asked to
be told. Added columns only.

Revision ID: sa_0010_lead_address
Revises: sa_0009_lead_sources
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0010_lead_address"
down_revision = "sa_0009_lead_sources"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"

_LEADS = (
    ("installation_place_id", sa.Uuid()),
    ("installation_latitude", sa.Numeric(9, 6)),
    ("installation_longitude", sa.Numeric(9, 6)),
    ("coverage_answer", sa.String(8)),
    ("coverage_asked_on", sa.Date()),
    ("tell_when_served_at", sa.DateTime(timezone=True)),
    ("tell_when_served_words", sa.String(500)),
)
_ENQUIRIES = (
    ("place_id", sa.Uuid()),
    ("street", sa.String(500)),
    ("latitude", sa.Numeric(9, 6)),
    ("longitude", sa.Numeric(9, 6)),
    ("coverage_answer", sa.String(8)),
)


_KEYS = (
    ("fk_sales_leads_place", "leads", "installation_place_id"),
    ("fk_sales_lead_enquiries_place", "lead_enquiries", "place_id"),
)


def upgrade() -> None:
    for table, columns in (("leads", _LEADS), ("lead_enquiries", _ENQUIRIES)):
        for name, type_ in columns:
            op.add_column(table, sa.Column(name, type_), schema=_SCHEMA)
    for name, table, column in _KEYS:
        op.create_foreign_key(
            name,
            table,
            "places",
            ["tenant_id", column],
            ["tenant_id", "id"],
            source_schema=_SCHEMA,
            referent_schema="public",
            ondelete="RESTRICT",
        )


def downgrade() -> None:
    for name, table, _column in _KEYS:
        op.drop_constraint(name, table, schema=_SCHEMA)
    for table, columns in (("leads", _LEADS), ("lead_enquiries", _ENQUIRIES)):
        for name, _type in columns:
            op.drop_column(table, name, schema=_SCHEMA)
