"""Posting projection: account-free consequences and settled-tax shares (GAP-7 B1).

Four additive, append-only, tenant-plane tables; nothing is backfilled and no
existing table or row changes (fact V1-V7 bytes stay as they were):

* ``posting_consequences``: exactly one account-free consequence per accounting
  fact, written in the fact's own transaction (``billing.posting.consequence.v1``);
* ``posting_tax_positions`` and ``posting_tax_movements``: billing's own
  derivation of the settled/unsettled split of each document's output tax (design
  5.4). A trigger keeps ``0 <= R <= D`` for every position;
* ``settlement_cash_destinations``: the structural bank/cash destination a
  settlement carries when accepted through ``AcceptSettlementV2``.

Every table has forced RLS, SELECT and INSERT for the online role `app_user`, and
the shared ``refuse_mutation`` trigger (no UPDATE, no DELETE). No downgrade.

WIDENING OF THE RESTRICTED OPENING PRINCIPAL (bi_0009 closure). An opening fact
(import, import reversal, hold admission, variance record and void) now writes its
consequence in the fact's own transaction (design 5.1), so a product that
provisioned the restricted opening principal by the bi_0009 closure must ALSO grant
it ``SELECT, INSERT ON mod_billing.posting_consequences`` (tenant plane only; no
platform table exists) before upgrading. Without it every opening write fails
closed with ``InsufficientPrivilege``. Nothing else is added: no UPDATE or DELETE
(the append-only trigger blocks them anyway), nothing on ``posting_tax_positions``,
``posting_tax_movements`` or ``settlement_cash_destinations`` (the principal's paths
never reach them), and FORCE RLS still applies. This migration issues no grant:
provisioning the principal is product-owned (bi_0009), and the repository has no
declarative home for that closure beyond the migration docstrings (bi_0009, bi_0013,
bi_0014) and the test fixture ``tests/billing_opening_window_fixtures.py``.
"""

from __future__ import annotations

# All DDL identifiers are closed Billing literals.
# ruff: noqa: S608
from datetime import datetime

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0022_posting_projection"
down_revision = "bi_0021_opening_late_items"
branch_labels = None
depends_on = None
_SCHEMA = "mod_billing"
_MONEY = sa.Numeric(20, 6)


def _fk_tenant(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id"],
        ["public.tenants.id"],
        name=f"fk_{table}_tenant",
        ondelete="CASCADE",
    )


def _created() -> sa.Column[datetime]:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    )


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.create_table(
        "posting_consequences",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("accounting_fact_id", sa.Uuid(), nullable=False),
        sa.Column("posting_group_id", sa.Uuid(), nullable=False),
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("fact_version", sa.Integer(), nullable=False),
        sa.Column("effect_kind", sa.String(40), nullable=False),
        sa.Column("disposition", sa.String(16), nullable=False),
        sa.Column("reason_code", sa.String(64)),
        sa.Column("consequence_digest", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        _created(),
        _fk_tenant("posting_consequences"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "accounting_fact_id"],
            [
                "mod_billing.accounting_facts.tenant_id",
                "mod_billing.accounting_facts.id",
            ],
            name="fk_posting_consequences_fact",
            ondelete="RESTRICT",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_posting_consequences_id"),
        sa.UniqueConstraint(
            "tenant_id", "accounting_fact_id", name="uq_posting_consequences_fact"
        ),
        sa.CheckConstraint(
            "disposition IN ('post', 'no_posting', 'opening') "
            "AND length(consequence_digest) = 64",
            name="ck_posting_consequences_shape",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "posting_tax_positions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("key_name", sa.String(32), nullable=False),
        sa.Column("key_value", sa.String(255), nullable=False),
        sa.Column("treatment_code", sa.String(120)),
        sa.Column("issued_on", sa.Date(), nullable=False),
        sa.Column("deferred", _MONEY, nullable=False),
        sa.Column("total", _MONEY, nullable=False),
        sa.Column("basis", _MONEY, nullable=False),
        sa.Column("open_initial", _MONEY, nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("minor_units", sa.Integer(), nullable=False),
        _created(),
        _fk_tenant("posting_tax_positions"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id", "billing_account_id"],
            [
                "mod_billing.documents.tenant_id",
                "mod_billing.documents.id",
                "mod_billing.documents.billing_account_id",
            ],
            name="fk_posting_tax_positions_document",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_posting_tax_positions_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "document_id",
            "key_name",
            "key_value",
            name="uq_posting_tax_positions_key",
        ),
        sa.CheckConstraint(
            "key_name IN ('tax_code_id', 'treatment_code', 'unkeyed_reason') AND deferred > 0 "
            "AND basis > 0 AND total >= basis AND open_initial >= 0 "
            "AND open_initial <= basis",
            name="ck_posting_tax_positions_shape",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "posting_tax_movements",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("position_id", sa.Uuid(), nullable=False),
        sa.Column("posting_group_id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("deferral_delta", _MONEY, nullable=False),
        sa.Column("current_delta", _MONEY, nullable=False),
        sa.Column("open_delta", _MONEY, nullable=False),
        sa.Column("carrier", sa.Boolean(), nullable=False),
        sa.Column("allocation_ref", sa.String(255), nullable=False, server_default=""),
        _created(),
        _fk_tenant("posting_tax_movements"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "position_id"],
            [
                "mod_billing.posting_tax_positions.tenant_id",
                "mod_billing.posting_tax_positions.id",
            ],
            name="fk_posting_tax_movements_position",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "posting_group_id"],
            ["mod_billing.posting_groups.tenant_id", "mod_billing.posting_groups.id"],
            name="fk_posting_tax_movements_group",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_posting_tax_movements_id"),
        sa.CheckConstraint(
            "kind IN ('defer', 'opening', 'release', 'unrelease', 'credit_reduce', "
            "'credit_current', 'closeout', 'uncloseout', 'reverse')",
            name="ck_posting_tax_movements_kind",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "settlement_cash_destinations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("settlement_id", sa.Uuid(), nullable=False),
        sa.Column("cash_destination_ref", sa.String(255), nullable=False),
        _created(),
        _fk_tenant("settlement_cash_destinations"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "settlement_id"],
            [
                "mod_billing.confirmed_settlements.tenant_id",
                "mod_billing.confirmed_settlements.id",
            ],
            name="fk_settlement_cash_destinations_settlement",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "settlement_id",
            name="uq_settlement_cash_destinations_settlement",
        ),
        sa.CheckConstraint(
            "length(trim(cash_destination_ref)) > 0",
            name="ck_settlement_cash_destinations_ref",
        ),
        schema=_SCHEMA,
    )
    for table in (
        "posting_consequences",
        "posting_tax_positions",
        "posting_tax_movements",
        "settlement_cash_destinations",
    ):
        op.execute(f"""
            ALTER TABLE mod_billing.{table} ENABLE ROW LEVEL SECURITY;
            ALTER TABLE mod_billing.{table} FORCE ROW LEVEL SECURITY;
            CREATE POLICY tenant_isolation ON mod_billing.{table}
              USING (tenant_id = current_setting('app.current_tenant', true)::uuid)
              WITH CHECK (tenant_id = current_setting('app.current_tenant', true)::uuid);
            REVOKE ALL ON mod_billing.{table} FROM PUBLIC, app_user, platform_api;
            GRANT SELECT, INSERT ON mod_billing.{table} TO app_user;
            CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE
              ON mod_billing.{table}
              FOR EACH ROW EXECUTE FUNCTION mod_billing.refuse_mutation();
        """)  # nosec B608 -- closed table identifiers; no input reaches this DDL
    op.execute("""
        CREATE FUNCTION mod_billing.admit_posting_tax_movement() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        DECLARE
            position record;
            remaining numeric;
        BEGIN
            SELECT * INTO position FROM mod_billing.posting_tax_positions p
             WHERE p.id = NEW.position_id AND p.tenant_id = NEW.tenant_id;
            IF position.id IS NULL THEN
                RAISE EXCEPTION 'posting tax movement needs its position'
                  USING ERRCODE = 'foreign_key_violation';
            END IF;
            SELECT coalesce(sum(m.deferral_delta), 0) + NEW.deferral_delta INTO remaining
              FROM mod_billing.posting_tax_movements m
             WHERE m.position_id = NEW.position_id AND m.tenant_id = NEW.tenant_id;
            IF remaining < 0 OR remaining > position.deferred THEN
                RAISE EXCEPTION 'posting tax movement leaves 0 <= R <= D'
                  USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER posting_tax_movements_admission BEFORE INSERT
          ON mod_billing.posting_tax_movements
          FOR EACH ROW EXECUTE FUNCTION mod_billing.admit_posting_tax_movement();
    """)


def downgrade() -> None:
    raise RuntimeError(
        "Posting consequences are append-only financial evidence; no downgrade"
    )
