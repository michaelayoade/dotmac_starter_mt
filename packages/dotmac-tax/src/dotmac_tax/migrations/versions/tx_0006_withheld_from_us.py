"""Tax withheld from us, a tax's last day, and which return holds each line.

Revision ID: tx_0006_withheld_from_us
Revises: tx_0005_tax_dependencies
Create Date: 2026-12-26

``withholding`` stays what we keep from a supplier and owe; ``withheld_from_us``
is a credit and is never part of a return's boxes. A tax code gets a last day.
Two new tables say which determinations a report counted and which a filed
return holds, each once. No row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "tx_0006_withheld_from_us"
down_revision = "tx_0005_tax_dependencies"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tax"


def _side_check(values: str) -> None:
    op.execute(f"ALTER TABLE {_SCHEMA}.tax_rules DROP CONSTRAINT ck_tax_rules_side")
    op.execute(
        f"ALTER TABLE {_SCHEMA}.tax_rules ADD CONSTRAINT ck_tax_rules_side "
        f"CHECK (transaction_side IN ({values}))"
    )


def _lines() -> None:
    op.create_table(
        "statutory_report_lines",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("report_id", sa.Uuid(), nullable=False),
        sa.Column("determination_set_id", sa.Uuid(), nullable=False),
        sa.Column("tax_code_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "report_id"],
            ["mod_tax.statutory_reports.tenant_id", "mod_tax.statutory_reports.id"],
            ondelete="RESTRICT",
            name="fk_statutory_report_lines_parent",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "determination_set_id"],
            [
                "mod_tax.tax_determination_sets.tenant_id",
                "mod_tax.tax_determination_sets.id",
            ],
            ondelete="RESTRICT",
            name="fk_statutory_report_lines_set",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_statutory_report_lines_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "report_id",
            "determination_set_id",
            "tax_code_id",
            name="uq_statutory_report_lines_line",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "tax_return_lines",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("return_id", sa.Uuid(), nullable=False),
        sa.Column("determination_set_id", sa.Uuid(), nullable=False),
        sa.Column("tax_code_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "return_id"],
            ["mod_tax.tax_returns.tenant_id", "mod_tax.tax_returns.id"],
            ondelete="RESTRICT",
            name="fk_tax_return_lines_parent",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "determination_set_id"],
            [
                "mod_tax.tax_determination_sets.tenant_id",
                "mod_tax.tax_determination_sets.id",
            ],
            ondelete="RESTRICT",
            name="fk_tax_return_lines_set",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_tax_return_lines_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "determination_set_id",
            "tax_code_id",
            name="uq_tax_return_lines_line",
        ),
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_tax.statutory_report_lines ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_tax.statutory_report_lines FORCE ROW LEVEL SECURITY;
        CREATE POLICY statutory_report_lines_tenant_isolation ON mod_tax.statutory_report_lines USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT ON mod_tax.statutory_report_lines TO app_user;
        CREATE TRIGGER protect_tax_evidence BEFORE UPDATE OR DELETE ON mod_tax.statutory_report_lines FOR EACH ROW EXECUTE FUNCTION mod_tax.protect_tax_evidence();
        ALTER TABLE mod_tax.tax_return_lines ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_tax.tax_return_lines FORCE ROW LEVEL SECURITY;
        CREATE POLICY tax_return_lines_tenant_isolation ON mod_tax.tax_return_lines USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, DELETE ON mod_tax.tax_return_lines TO app_user;
        """
    )


def upgrade() -> None:
    bind = op.get_bind()
    previous = str(
        bind.scalar(sa.text("SELECT pg_catalog.current_setting('lock_timeout')"))
    )
    bind.execute(sa.text("SELECT pg_catalog.set_config('lock_timeout', '5s', true)"))
    _side_check("'input','output','withholding','withheld_from_us','liability'")
    op.add_column(
        "tax_codes", sa.Column("ends_on", sa.Date(), nullable=True), schema=_SCHEMA
    )
    _lines()
    bind.execute(
        sa.text("SELECT pg_catalog.set_config('lock_timeout', :previous, true)"),
        {"previous": previous},
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM mod_tax.tax_rules "
            "WHERE transaction_side = 'withheld_from_us')"
        )
    ):
        raise RuntimeError(
            "cannot downgrade tx_0006: rules for tax withheld from us exist"
        )
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM mod_tax.tax_codes WHERE ends_on IS NOT NULL) "
            "OR EXISTS (SELECT 1 FROM mod_tax.statutory_report_lines) "
            "OR EXISTS (SELECT 1 FROM mod_tax.tax_return_lines)"
        )
    ):
        raise RuntimeError("cannot downgrade tx_0006: its records exist")
    op.drop_table("tax_return_lines", schema=_SCHEMA)
    op.drop_table("statutory_report_lines", schema=_SCHEMA)
    op.drop_column("tax_codes", "ends_on", schema=_SCHEMA)
    _side_check("'input','output','withholding','liability'")
