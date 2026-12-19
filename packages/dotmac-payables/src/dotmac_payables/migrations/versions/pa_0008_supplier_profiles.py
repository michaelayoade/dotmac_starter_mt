"""Supplier profiles: payables' own trading terms with a supplier.

Revision ID: pa_0008_supplier_profiles
Revises: pa_0007_separation_policy

One new table, ``mod_payables.supplier_profiles``; no released table changes. The
supplier's name stays on the Party, contact points with Party's contact points and
bank details with the payee owner, so none of them has a column here. A profile
links to its Party through the composite key ``(tenant_id, party_id)``, which the
``party_person_catalog.v1`` requirement proves. The requirement is declared in
``REQUIRES`` and ``depends_on``, and the live catalog is checked before any DDL.

Access: row-level security is enabled and forced. ``app_user`` can SELECT and INSERT,
and UPDATE every column except ``id``, ``tenant_id``, ``party_id`` and
``created_at``. There is no DELETE (suppliers are deactivated) and nothing is
granted to PUBLIC.

Downgrade refuses while any profile exists: profiles are the only record of the
terms, so removing the table needs a forward correction.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pa_0008_supplier_profiles"
down_revision = "pa_0007_separation_policy"
branch_labels = None

REQUIRES = ("party_person_catalog.v1",)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_payables"
_TABLE = "supplier_profiles"
_QUALIFIED = f"{_SCHEMA}.{_TABLE}"

# Frozen copies: a released migration must not change if the model later does.
# tests/architecture/test_payables_module.py asserts these equal the model today.
SUPPLIER_PROFILE_KIND_CHECK = (
    "supplier_kind IN ('vendor', 'contractor', 'service_provider', 'utility',"
    " 'government', 'related_party')"
)
SUPPLIER_PROFILE_TERMS_CHECK = "payment_terms_days >= 0"
SUPPLIER_PROFILE_CURRENCY_CHECK = "currency_code ~ '^[A-Z]{3}$'"
# btrim with exactly the characters Python's str.strip() removes (the service strips
# with it), so a code padded with a tab or a no-break space is refused too. `\v` is
# not written: PostgreSQL would read it as the letter v.
SUPPLIER_PROFILE_CODE_CHECK = (
    "code <> '' AND code = btrim(code, E' "
    "\\u0009\\u000a\\u000b\\u000c\\u000d\\u001c\\u001d\\u001e\\u001f\\u0085\\u00a0"
    "\\u1680\\u2000\\u2001\\u2002\\u2003\\u2004\\u2005\\u2006\\u2007\\u2008\\u2009"
    "\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000')"
)
SUPPLIER_PROFILE_RELATED_KIND_CHECK = (
    "supplier_kind <> 'related_party' OR is_related_party"
)
SUPPLIER_PROFILE_RELATED_TEXT_CHECK = (
    "is_related_party OR related_party_relationship IS NULL"
)

# Every column the application role may change after insert. The identity, the
# tenant, the Party link and the creation time are fixed for the row's life.
_UPDATABLE = (
    "code",
    "supplier_kind",
    "tax_number",
    "registration_number",
    "payment_terms_days",
    "currency_code",
    "withholding_applicable",
    "withholding_tax_code_ref",
    "default_tax_code_ref",
    "default_expense_account_ref",
    "default_liability_account_ref",
    "is_related_party",
    "related_party_relationship",
    "contact_name",
    "billing_address",
    "remittance_address",
    "is_active",
    "updated_at",
)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("party_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("supplier_kind", sa.String(32), nullable=False),
        sa.Column("tax_number", sa.String(50), nullable=True),
        sa.Column("registration_number", sa.String(50), nullable=True),
        sa.Column("payment_terms_days", sa.Integer(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column(
            "withholding_applicable",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("withholding_tax_code_ref", sa.String(255), nullable=True),
        sa.Column("default_tax_code_ref", sa.String(255), nullable=True),
        sa.Column("default_expense_account_ref", sa.String(255), nullable=True),
        sa.Column("default_liability_account_ref", sa.String(255), nullable=True),
        sa.Column(
            "is_related_party",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("related_party_relationship", sa.Text(), nullable=True),
        sa.Column("contact_name", sa.String(200), nullable=True),
        sa.Column("billing_address", sa.Text(), nullable=True),
        sa.Column("remittance_address", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_supplier_profiles_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["public.parties.tenant_id", "public.parties.id"],
            ondelete="RESTRICT",
            name="fk_supplier_profiles_tenant_party",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_supplier_profiles_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id", "party_id", name="uq_supplier_profiles_tenant_party"
        ),
        sa.UniqueConstraint(
            "tenant_id", "code", name="uq_supplier_profiles_tenant_code"
        ),
        sa.CheckConstraint(
            SUPPLIER_PROFILE_KIND_CHECK, name="ck_supplier_profiles_kind"
        ),
        sa.CheckConstraint(
            SUPPLIER_PROFILE_TERMS_CHECK, name="ck_supplier_profiles_terms"
        ),
        sa.CheckConstraint(
            SUPPLIER_PROFILE_CURRENCY_CHECK, name="ck_supplier_profiles_currency"
        ),
        sa.CheckConstraint(
            SUPPLIER_PROFILE_CODE_CHECK, name="ck_supplier_profiles_code"
        ),
        sa.CheckConstraint(
            SUPPLIER_PROFILE_RELATED_KIND_CHECK,
            name="ck_supplier_profiles_related_kind",
        ),
        sa.CheckConstraint(
            SUPPLIER_PROFILE_RELATED_TEXT_CHECK,
            name="ck_supplier_profiles_related_text",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_supplier_profiles_tenant_active",
        _TABLE,
        ["tenant_id", "is_active"],
        schema=_SCHEMA,
    )
    # Deliberately NOT unique: two suppliers may share a tax number, and the
    # duplicates are reported, never merged.
    op.create_index(
        "ix_supplier_profiles_tenant_tax_number",
        _TABLE,
        ["tenant_id", "tax_number"],
        schema=_SCHEMA,
        postgresql_where=sa.text("tax_number IS NOT NULL"),
    )
    op.execute(f"ALTER TABLE {_QUALIFIED} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {_QUALIFIED} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {_QUALIFIED}"
        " USING (tenant_id=public.app_current_tenant_id())"
        " WITH CHECK (tenant_id=public.app_current_tenant_id());"
    )
    # Nothing is inherited from default privileges: the grants below are the whole list.
    op.execute(f"REVOKE ALL ON {_QUALIFIED} FROM PUBLIC, app_user;")
    op.execute(f"GRANT SELECT, INSERT ON {_QUALIFIED} TO app_user;")
    op.execute(f"GRANT UPDATE ({', '.join(_UPDATABLE)}) ON {_QUALIFIED} TO app_user;")


def downgrade() -> None:
    # Profiles are the only record of the trading terms: a schema rollback cannot
    # discard them. Once populated, recovery requires a forward correction.
    # FORCE RLS filters a migration role without BYPASSRLS to zero rows when the tenant
    # setting is unset, which would read "empty" and drop the table with its data.
    # With row_security off PostgreSQL errors instead of filtering, so the probe
    # below fails closed.
    op.get_bind().execute(
        sa.text("SELECT pg_catalog.set_config('row_security', 'off', true)")
    )
    op.execute(f"LOCK TABLE {_QUALIFIED} IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM mod_payables.supplier_profiles)")
    ):
        raise RuntimeError("supplier profiles require forward correction")
    op.drop_table(_TABLE, schema=_SCHEMA)
