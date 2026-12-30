"""Retention cases, the contacts made, and the two lists they choose from.

Revision ID: cu_0010_retention
Revises: cu_0009_came_by_accepted_by
"""

import sqlalchemy as sa

from alembic import op

revision = "cu_0010_retention"
down_revision = "cu_0009_came_by_accepted_by"
branch_labels = None
depends_on = None

_SCHEMA = "mod_customers"
_LISTS = ("customer_retention_reasons", "customer_retention_outcomes")
_CASES = "customer_retention_cases"
_CONTACTS = "customer_retention_contacts"


def _moment(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def _common() -> tuple[sa.Column[object], ...]:
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        _moment("created_at"),
        _moment("updated_at"),
    )


def _tenant(table: str) -> tuple[sa.Constraint, ...]:
    return (
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{table}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
    )


def _link(table: str, column: str, target: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{_SCHEMA}.{target}.tenant_id", f"{_SCHEMA}.{target}.id"],
        ondelete="RESTRICT",
        name=f"fk_{table}_{column}",
    )


def _index(table: str, column: str) -> None:
    op.create_index(
        f"ix_{table}_{column}", table, ["tenant_id", column], schema=_SCHEMA
    )


def _guard(table: str) -> None:
    where = f"{_SCHEMA}.{table}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same});"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user;")


def upgrade() -> None:
    for table in _LISTS:
        op.create_table(
            table,
            *_common(),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
            *_tenant(table),
            sa.UniqueConstraint(
                "tenant_id",
                "name",
                name=f"uq_{table.removeprefix('customer_')}_name",
            ),
            schema=_SCHEMA,
        )
        _guard(table)
    op.create_table(
        _CASES,
        *_common(),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("opened_on", sa.Date(), nullable=False),
        sa.Column("concern", sa.String(200)),
        sa.Column("reason_id", sa.Uuid()),
        sa.Column("owner_id", sa.Uuid()),
        sa.Column("next_on", sa.Date()),
        sa.Column("promised_on", sa.Date()),
        sa.Column("promise_note", sa.String(400)),
        sa.Column("arrangement_id", sa.Uuid()),
        sa.Column("status", sa.String(4), nullable=False, server_default="open"),
        sa.Column("closed_on", sa.Date()),
        sa.Column("closed_why", sa.String(500)),
        *_tenant(_CASES),
        _link(_CASES, "account_id", "customer_accounts"),
        _link(_CASES, "reason_id", "customer_retention_reasons"),
        sa.CheckConstraint(
            "status IN ('open', 'kept', 'lost')", name=f"ck_{_CASES}_status"
        ),
        schema=_SCHEMA,
    )
    _index(_CASES, "account_id")
    _index(_CASES, "reason_id")
    op.create_index(
        "uq_retention_cases_open",
        _CASES,
        ["tenant_id", "account_id"],
        unique=True,
        postgresql_where=sa.text("status = 'open'"),
        schema=_SCHEMA,
    )
    _guard(_CASES)
    op.create_table(
        _CONTACTS,
        *_common(),
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("contacted_on", sa.Date(), nullable=False),
        sa.Column("outcome_id", sa.Uuid(), nullable=False),
        sa.Column("note", sa.String(2000)),
        sa.Column("offered", sa.String(400)),
        sa.Column(
            "first_contact", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("by_id", sa.Uuid(), nullable=False),
        *_tenant(_CONTACTS),
        _link(_CONTACTS, "case_id", _CASES),
        _link(_CONTACTS, "outcome_id", "customer_retention_outcomes"),
        schema=_SCHEMA,
    )
    _index(_CONTACTS, "case_id")
    _index(_CONTACTS, "outcome_id")
    _guard(_CONTACTS)


def downgrade() -> None:
    for table in (_CONTACTS, _CASES, *_LISTS):
        op.drop_table(table, schema=_SCHEMA)
