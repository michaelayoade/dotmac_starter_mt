"""One payment for several customers: the list and its lines (tenant plane).

Revision ID: bi_0045_payments_for_others
Revises: bi_0044_paid_time_waits

Two new tables; a hold may say "for_others", a payment may name the payment it
was passed on from, and money drawn from a payment may say "passed_on". No money
is in the new tables: held money is in funding_holds, booked money in postings.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0045_payments_for_others"
down_revision = "bi_0044_paid_time_waits"
branch_labels = None
depends_on = None

_SCHEMA = "mod_billing"
_LISTS = "payments_for_others"
_LINES = "payment_for_others_lines"


def _common() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    ]


def _key(table: str) -> list[sa.schema.SchemaItem]:
    return [
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{table}_tenant",
            ondelete="CASCADE",
        ),
    ]


def _within(table: str, column: str, target: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{_SCHEMA}.{target}.tenant_id", f"{_SCHEMA}.{target}.id"],
        name=f"fk_{table}_{column}",
        ondelete="RESTRICT",
    )


def _rows(table: str) -> None:
    op.execute(f"""
        ALTER TABLE {_SCHEMA}.{table} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {_SCHEMA}.{table} FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON {_SCHEMA}.{table}
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        REVOKE ALL ON {_SCHEMA}.{table} FROM PUBLIC, app_user, platform_api;
        GRANT SELECT, INSERT, UPDATE, DELETE ON {_SCHEMA}.{table} TO app_user;
    """)  # nosec B608 -- closed identifiers; no input reaches this DDL


def _hold_kinds(said: str) -> None:
    check = "ck_funding_holds_why"
    op.drop_constraint(check, "funding_holds", schema=_SCHEMA, type_="check")
    op.create_check_constraint(check, "funding_holds", said, schema=_SCHEMA)


def _drawn_kinds(said: str) -> None:
    check = "ck_allocation_effect_kind"
    op.drop_constraint(check, "allocation_effects", schema=_SCHEMA, type_="check")
    op.create_check_constraint(check, "allocation_effects", said, schema=_SCHEMA)


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.create_table(
        _LISTS,
        *_common(),
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("note", sa.String(200), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        *_key(_LISTS),
        _within(_LISTS, "billing_account_id", "billing_accounts"),
        sa.CheckConstraint(
            "status IN ('draft','waiting','ended')", name=f"ck_{_LISTS}_status"
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        _LINES,
        *_common(),
        sa.Column("list_id", sa.Uuid(), nullable=False),
        sa.Column("line_number", sa.Integer(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("customer_account_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("why", sa.String(200)),
        sa.Column("amount_paid", sa.Numeric(20, 6)),
        *_key(_LINES),
        _within(_LINES, "list_id", _LISTS),
        _within(_LINES, "invoice_id", "documents"),
        _within(_LINES, "customer_account_id", "billing_accounts"),
        sa.CheckConstraint("amount > 0", name=f"ck_{_LINES}_amount"),
        sa.CheckConstraint(
            "state IN ('chosen','waiting','paid','left_out','taken_back')",
            name=f"ck_{_LINES}_state",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_payment_for_others_waiting",
        _LINES,
        ["tenant_id", "invoice_id"],
        unique=True,
        postgresql_where=sa.text("state = 'waiting'"),
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{_LINES}_list", _LINES, ["tenant_id", "list_id"], schema=_SCHEMA
    )
    _rows(_LISTS)
    _rows(_LINES)
    _hold_kinds("why IN ('charge', 'pay_back', 'for_others')")
    op.add_column(
        "confirmed_settlements",
        sa.Column("passed_from_settlement_id", sa.Uuid()),
        schema=_SCHEMA,
    )
    op.create_foreign_key(
        "fk_settlements_passed_from",
        "confirmed_settlements",
        "confirmed_settlements",
        ["tenant_id", "passed_from_settlement_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_settlements_passed_from",
        "confirmed_settlements",
        ["tenant_id", "passed_from_settlement_id"],
        schema=_SCHEMA,
        postgresql_where=sa.text("passed_from_settlement_id IS NOT NULL"),
    )
    _drawn_kinds(
        "effect_kind IN ('allocation', 'deallocation', 'reallocation', 'refund', "
        "'passed_on', 'reversal')"
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    # refused by the database while such a hold is on file: history stays
    _hold_kinds("why IN ('charge', 'pay_back')")
    _drawn_kinds(
        "effect_kind IN ('allocation', 'deallocation', 'reallocation', 'refund', "
        "'reversal')"
    )
    op.drop_column("confirmed_settlements", "passed_from_settlement_id", schema=_SCHEMA)
    op.drop_table(_LINES, schema=_SCHEMA)
    op.drop_table(_LISTS, schema=_SCHEMA)
