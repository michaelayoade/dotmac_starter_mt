"""Reusable contract wordings, and which one a contract's text came from.

Revision ID: cg_0005_contract_wordings
Revises: cg_0004_customer_contracts
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "cg_0005_contract_wordings"
down_revision = "cg_0004_customer_contracts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_agreements"
_TABLE = f"{_SCHEMA}.contract_wordings"


def _moment(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("commercial_agreements"):
        return
    op.create_table(
        "contract_wordings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("version", sa.Integer()),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        _moment("created_at"),
        _moment("updated_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_contract_wordings_tenant_id"),
        sa.UniqueConstraint(
            "tenant_id", "name", "version", name="uq_contract_wordings_version"
        ),
        schema=_SCHEMA,
    )
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY contract_wordings_tenant_isolation ON {_TABLE} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"REVOKE ALL ON TABLE {_TABLE} FROM platform_api")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {_TABLE} TO app_user")
    # a published text is never rewritten, whoever asks
    op.execute(
        f"CREATE FUNCTION {_SCHEMA}.contract_wording_stays() RETURNS trigger "
        "LANGUAGE plpgsql SET search_path = pg_catalog AS $$ BEGIN "
        "IF OLD.status <> 'draft' AND (NEW.body, NEW.name, NEW.version) "
        "IS DISTINCT FROM (OLD.body, OLD.name, OLD.version) THEN "
        "RAISE EXCEPTION 'a published wording is never changed'; END IF; "
        "RETURN NEW; END $$"
    )
    op.execute(
        f"CREATE TRIGGER contract_wording_stays BEFORE UPDATE ON {_TABLE} "
        f"FOR EACH ROW EXECUTE FUNCTION {_SCHEMA}.contract_wording_stays()"
    )
    op.add_column(
        "customer_contracts", sa.Column("wording_id", sa.Uuid()), schema=_SCHEMA
    )
    op.add_column(
        "contract_versions", sa.Column("wording_id", sa.Uuid()), schema=_SCHEMA
    )
    op.add_column(
        "contract_versions",
        sa.Column(
            "changed_wording", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema=_SCHEMA,
    )
    for table in ("customer_contracts", "contract_versions"):
        op.create_foreign_key(
            f"fk_{table}_wording",
            table,
            "contract_wordings",
            ["tenant_id", "wording_id"],
            ["tenant_id", "id"],
            source_schema=_SCHEMA,
            referent_schema=_SCHEMA,
        )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("commercial_agreements"):
        return
    op.drop_column("contract_versions", "changed_wording", schema=_SCHEMA)
    op.drop_column("contract_versions", "wording_id", schema=_SCHEMA)
    op.drop_column("customer_contracts", "wording_id", schema=_SCHEMA)
    op.drop_table("contract_wordings", schema=_SCHEMA)
    op.execute(f"DROP FUNCTION {_SCHEMA}.contract_wording_stays()")
