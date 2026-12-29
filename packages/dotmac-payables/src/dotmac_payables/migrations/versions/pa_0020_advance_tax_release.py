"""D-721: the deferred tax an advance releases when it is taken off a bill.

Revision ID: pa_0020_advance_tax_release
Revises: pa_0019_advance_withholding
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "pa_0020_advance_tax_release"
down_revision = "pa_0019_advance_withholding"
branch_labels = None
depends_on = None

_S = "mod_payables"
_T = "supplier_advance_tax_releases"


def _fk(name: str, column: str, target: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{_S}.{target}.tenant_id", f"{_S}.{target}.id"],
        name=name,
        ondelete="RESTRICT",
    )


def upgrade() -> None:
    op.create_table(
        _T,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("use_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("policy_id", sa.Uuid(), nullable=False),
        sa.Column("deferral_account_ref", sa.String(255), nullable=False),
        sa.Column("release_account_ref", sa.String(255), nullable=False),
        sa.Column("amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("reverses", sa.Boolean(), nullable=False),
        sa.Column("released_on", sa.Date(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_T}_tenant",
            ondelete="CASCADE",
        ),
        _fk(f"fk_{_T}_use", "use_id", "supplier_advance_uses"),
        _fk(f"fk_{_T}_invoice", "invoice_id", "supplier_invoices"),
        _fk(f"fk_{_T}_policy", "policy_id", "tax_deferral_policies"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_T}_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "use_id",
            "deferral_account_ref",
            "reverses",
            name=f"uq_{_T}_release",
        ),
        sa.CheckConstraint(
            "(reverses AND amount < 0) OR (NOT reverses AND amount > 0)",
            name=f"ck_{_T}_amount",
        ),
        sa.CheckConstraint(
            "deferral_account_ref <> release_account_ref",
            name=f"ck_{_T}_accounts",
        ),
        schema=_S,
    )
    op.create_index(
        f"ix_{_T}_tenant_invoice", _T, ["tenant_id", "invoice_id"], schema=_S
    )
    where = f"{_S}.{_T}"
    op.execute(
        f"CREATE TRIGGER {_T}_immutable BEFORE UPDATE OR DELETE ON {where} "
        f"FOR EACH ROW EXECUTE FUNCTION {_S}.protect_immutable_payables_evidence()"
    )
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_T}_tenant_isolation ON {where} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT ON {where} TO app_user")


def downgrade() -> None:
    # Release rows are financial evidence: a rollback cannot discard them.
    held = sa.select(sa.literal(1)).select_from(sa.table(_T, schema=_S))
    if op.get_bind().scalar(held.limit(1)):
        raise RuntimeError(f"{_T} holds records: nothing is taken away")
    op.drop_table(_T, schema=_S)
