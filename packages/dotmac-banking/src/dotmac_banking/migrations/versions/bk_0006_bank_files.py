"""Bank files, their lines, and the record that a payment is taken once.

The sealed number of a line is guarded like every record secret.

Revision ID: bk_0006_bank_files
Revises: bk_0005_numbers_and_left_overs
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "bk_0006_bank_files"
down_revision = "bk_0005_numbers_and_left_overs"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_banking"
_MONEY = sa.Numeric(20, 6)
_SEALED = "account_secret_sealed"


def _id(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.Uuid(), nullable=nullable)


def _text(name: str, length: int, *, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.String(length), nullable=nullable)


def _moment(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _table(name: str, *items: sa.schema.SchemaItem) -> None:
    op.create_table(
        name,
        _id("id"),
        _id("tenant_id"),
        *items,
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{name}_tenant",
            ondelete="CASCADE",
        ),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{name}"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    # Never deleted: what was sent to a bank stays.
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user")


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)

    _table(
        "payment_claims",
        _text("source_kind", 80),
        _id("source_id"),
        _text("way", 8),
        _id("file_line_id", nullable=True),
        _text("reference", 200),
        _id("claimed_by_id"),
        _moment("claimed_at"),
        _id("released_by_id", nullable=True),
        _moment("released_at", nullable=True),
        _text("release_reason", 500, nullable=True),
        sa.CheckConstraint("way IN ('file','hand')", name="ck_payment_claims_way"),
    )
    op.create_index(
        "uq_payment_claims_live",
        "payment_claims",
        ["tenant_id", "source_kind", "source_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("released_at IS NULL"),
    )

    _table(
        "bank_files",
        _id("account_id"),
        _text("currency_code", 3),
        _text("status", 20),
        _text("request_ref", 200),
        _text("items_digest", 64),
        sa.Column("line_count", sa.Integer(), nullable=False),
        sa.Column("total", _MONEY, nullable=False),
        _id("made_by_id"),
        _moment("made_at"),
        sa.UniqueConstraint("tenant_id", "request_ref", name="uq_bank_files_request"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [f"{_SCHEMA}.bank_accounts.tenant_id", f"{_SCHEMA}.bank_accounts.id"],
            ondelete="RESTRICT",
            name="fk_bank_files_account",
        ),
    )

    _table(
        "bank_file_lines",
        _id("file_id"),
        sa.Column("line_number", sa.Integer(), nullable=False),
        _text("source_kind", 80),
        _id("source_id"),
        _text("payee_ref", 200),
        _text("payee_name", 200),
        _text("bank_code", 40),
        sa.Column(_SEALED, sa.Text(), nullable=False),
        sa.Column("amount", _MONEY, nullable=False),
        _text("currency_code", 3),
        _text("reference", 35),
        _text("status", 20),
        _id("said_by_id", nullable=True),
        _moment("said_at", nullable=True),
        sa.Column("paid_on", sa.Date()),
        _text("bank_reference", 200, nullable=True),
        _text("reason", 500, nullable=True),
        sa.UniqueConstraint(
            "tenant_id", "file_id", "line_number", name="uq_bank_file_lines_number"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "file_id"],
            [f"{_SCHEMA}.bank_files.tenant_id", f"{_SCHEMA}.bank_files.id"],
            ondelete="RESTRICT",
            name="fk_bank_file_lines_file",
        ),
        sa.CheckConstraint(
            "status IN ('waiting','paid','not_paid','unknown','left_out')",
            name="ck_bank_file_lines_status",
        ),
        sa.CheckConstraint("amount > 0", name="ck_bank_file_lines_amount"),
    )
    op.execute(
        f"CREATE TRIGGER app_key_guard_{_SEALED} BEFORE INSERT OR UPDATE ON "
        f"{_SCHEMA}.bank_file_lines FOR EACH ROW EXECUTE FUNCTION "
        f"public.app_key_guard('{_SEALED}')"
    )

    _table(
        "bank_file_takes",
        _id("file_id"),
        _id("taken_by_id"),
        _moment("taken_at"),
        _text("reason", 500),
        _text("layout_code", 120),
        sa.Column("layout_version", sa.Integer(), nullable=False),
        sa.Column("line_count", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "file_id"],
            [f"{_SCHEMA}.bank_files.tenant_id", f"{_SCHEMA}.bank_files.id"],
            ondelete="RESTRICT",
            name="fk_bank_file_takes_file",
        ),
    )
    # A record of what happened: added to, never rewritten.
    op.execute("REVOKE UPDATE ON mod_banking.bank_file_takes FROM app_user")


def downgrade() -> None:
    for name in ("bank_file_takes", "bank_file_lines", "bank_files", "payment_claims"):
        op.drop_table(name, schema=_SCHEMA)
