"""The person or company of a customer, contacts, marks, addresses, one set of
status words and the category.

Rows written, tenant by tenant under its own row security: the old status words
become the new ones; the category is taken from the old segment where it says
one; every account without a person or company gets one of its own. Nothing is
merged: possible doubles are shown to staff.

Revision ID: cu_0005_party_contacts_addresses
Revises: cu_0004_tenant_settings
Create Date: 2026-12-26
"""

# S608: only this file's own constant names are written into SQL; values are bound.
# ruff: noqa: S608

from __future__ import annotations

import logging
from collections.abc import Iterator
from uuid import uuid4

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "cu_0005_party_contacts_addresses"
down_revision = "cu_0004_tenant_settings"
branch_labels = None

REQUIRES = ("party_person_catalog.v1", "places.v1")
#: Only the need the others come before: named twice, Alembic takes a head away
#: that isn't there (D-2606, scripts/step_heads.py). All are asked for below.
depends_on = resolve_depends_on(("places.v1",))

_SCHEMA = "mod_customers"
_ACCOUNTS = "customer_accounts"
_STATUSES = "'new', 'active', 'suspended', 'blocked', 'disabled', 'closed'"
#: Old status word to new.
_STATUS_WORDS = {
    "PROSPECT": "new",
    "ACTIVE": "active",
    "SUSPENDED": "suspended",
    "CLOSED": "closed",
}
_CATEGORIES = "'residential', 'business', 'government', 'ngo'"
#: Old segment to category; another segment says none.
_SEGMENTS = {
    "RESIDENTIAL": "residential",
    "HOME": "residential",
    "PERSONAL": "residential",
    "INDIVIDUAL": "residential",
    "BUSINESS": "business",
    "SME": "business",
    "ENTERPRISE": "business",
    "GOVERNMENT": "government",
    "NGO": "ngo",
}
_FLAGS = ("account_messages", "general_messages", "sms_whatsapp", "push_messages")


def _bool(name: str, default: bool) -> sa.Column[bool]:
    return sa.Column(
        name,
        sa.Boolean(),
        nullable=False,
        server_default=sa.true() if default else sa.false(),
    )


def _moment(name: str, *, now: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=not now,
        server_default=sa.func.now() if now else None,
    )


def _text(name: str, length: int | None, *, needed: bool = False):
    held = sa.Text() if length is None else sa.String(length)
    return sa.Column(name, held, nullable=not needed)


def _record(table: str, *items: sa.schema.SchemaItem) -> None:
    op.create_table(
        table,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        _moment("created_at", now=True),
        _moment("updated_at", now=True),
        *items,
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{table}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{table}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same});"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user;")


def _key(table: str, column: str, target: str) -> sa.ForeignKeyConstraint:
    schema = "public" if target in ("parties", "places") else _SCHEMA
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{schema}.{target}.tenant_id", f"{schema}.{target}.id"],
        ondelete="RESTRICT",
        name=f"fk_{table}_{column}",
    )


def _index(table: str, column: str) -> None:
    op.create_index(
        f"ix_{table}_{column}", table, ["tenant_id", column], schema=_SCHEMA
    )


def _each_tenant(bind: sa.Connection) -> Iterator[object]:
    """Row security is forced on these tables: rows are written as the tenant."""
    setting = sa.text(
        "SELECT pg_catalog.set_config('app.current_tenant', :tenant, true)"
    )
    for tenant_id in bind.scalars(sa.text("SELECT id FROM public.tenants")).all():
        bind.execute(setting, {"tenant": str(tenant_id)})
        yield tenant_id
    bind.execute(setting, {"tenant": ""})


def _words(bind: sa.Connection, tenant_id: object, words: dict[str, str]) -> None:
    for old, new in words.items():
        bind.execute(
            sa.text(
                f"UPDATE {_SCHEMA}.{_ACCOUNTS} SET status = :new "
                "WHERE tenant_id = :tenant AND status = :old"
            ),
            {"tenant": tenant_id, "old": old, "new": new},
        )


def _categories(bind: sa.Connection, tenant_id: object) -> None:
    for segment, category in _SEGMENTS.items():
        bind.execute(
            sa.text(
                f"UPDATE {_SCHEMA}.{_ACCOUNTS} a SET category = :category "
                f"FROM {_SCHEMA}.customer_profiles p "
                "WHERE a.tenant_id = :tenant AND p.tenant_id = a.tenant_id "
                "AND p.account_id = a.id AND upper(btrim(p.segment)) = :segment"
            ),
            {"tenant": tenant_id, "segment": segment, "category": category},
        )


def _parties(bind: sa.Connection, tenant_id: object) -> int:
    """One person or company for each account that names none. An account
    already linked to a person of this database keeps that one. A business,
    government or NGO account becomes a company, every other one a person;
    where the segment does not say residential either, the account is marked
    for staff to check. Returns how many were marked."""
    link = f"{_SCHEMA}.customer_party_references"
    bind.execute(
        sa.text(
            f"UPDATE {_SCHEMA}.{_ACCOUNTS} a SET party_id = p.id "
            f"FROM {link} r, public.parties p "
            "WHERE a.tenant_id = :tenant AND a.party_id IS NULL "
            "AND r.tenant_id = a.tenant_id AND r.account_id = a.id "
            "AND r.party_system = 'dotmac_kernel' AND r.role = 'ACCOUNT_HOLDER' "
            "AND p.tenant_id = a.tenant_id AND p.id::text = r.party_reference"
        ),
        {"tenant": tenant_id},
    )
    rows = bind.execute(
        sa.text(
            f"SELECT id, display_name, category FROM {_SCHEMA}.{_ACCOUNTS} "
            "WHERE tenant_id = :tenant AND party_id IS NULL "
            "ORDER BY account_number"
        ),
        {"tenant": tenant_id},
    ).all()
    unsure = 0
    for account_id, name, category in rows:
        if category is None:
            unsure += 1
            bind.execute(
                sa.text(
                    f"UPDATE {_SCHEMA}.{_ACCOUNTS} SET kind_to_check = true "
                    "WHERE tenant_id = :tenant AND id = :account"
                ),
                {"tenant": tenant_id, "account": account_id},
            )
        company = category in ("business", "government", "ngo")
        given = {
            "party": uuid4(),
            "tenant": tenant_id,
            "account": account_id,
            "name": name,
        }
        bind.execute(
            sa.text(
                "INSERT INTO public.parties (id, tenant_id, party_type, "
                "display_name, is_active, custom_fields, created_at, updated_at) "
                "VALUES (:party, :tenant, :type, :name, true, '{}', now(), now())"
            ),
            {**given, "type": "organization" if company else "person"},
        )
        if company:
            sql = (
                "INSERT INTO public.party_organizations (party_id, legal_name) "
                "VALUES (:party, :name)"
            )
        else:
            # the old name is one text: it is not split by guess
            sql = (
                "INSERT INTO public.party_persons (party_id, first_name, last_name) "
                "VALUES (:party, left(:name, 100), '')"
            )
        bind.execute(sa.text(sql), given)
        bind.execute(
            sa.text(
                f"UPDATE {_SCHEMA}.{_ACCOUNTS} SET party_id = :party "
                "WHERE tenant_id = :tenant AND id = :account"
            ),
            given,
        )
        bind.execute(
            sa.text(
                f"INSERT INTO {link} (id, tenant_id, account_id, party_system, "
                "party_reference, role, created_at, updated_at) VALUES "
                "(:id, :tenant, :account, 'dotmac_kernel', :reference, "
                "'ACCOUNT_HOLDER', now(), now())"
            ),
            {**given, "id": uuid4(), "reference": str(given["party"])},
        )
    return unsure


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)

    op.add_column(_ACCOUNTS, sa.Column("party_id", sa.Uuid()), schema=_SCHEMA)
    # no default first, so existing accounts are not given a made-up date
    op.add_column(_ACCOUNTS, sa.Column("customer_since", sa.Date()), schema=_SCHEMA)
    op.alter_column(
        _ACCOUNTS,
        "customer_since",
        server_default=sa.func.current_date(),
        schema=_SCHEMA,
    )
    op.add_column(_ACCOUNTS, _bool("kind_to_check", False), schema=_SCHEMA)
    op.add_column(_ACCOUNTS, sa.Column("category", sa.String(16)), schema=_SCHEMA)
    op.create_check_constraint(
        "ck_customer_accounts_category",
        _ACCOUNTS,
        f"category IN ({_CATEGORIES})",
        schema=_SCHEMA,
    )
    for name in _FLAGS:
        op.add_column(_ACCOUNTS, _bool(name, True), schema=_SCHEMA)
    op.create_foreign_key(
        "fk_customer_accounts_party_id",
        _ACCOUNTS,
        "parties",
        ["tenant_id", "party_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="public",
        ondelete="RESTRICT",
    )
    _index(_ACCOUNTS, "party_id")
    op.drop_constraint(
        "ck_customer_accounts_status", _ACCOUNTS, type_="check", schema=_SCHEMA
    )
    bind = op.get_bind()
    unsure = 0
    for tenant_id in _each_tenant(bind):
        _words(bind, tenant_id, _STATUS_WORDS)
        _categories(bind, tenant_id)
        unsure += _parties(bind, tenant_id)
    logging.getLogger("alembic.runtime.migration").warning(
        "customers: %s account(s) taken as a person without the segment saying "
        "so; they are on the list 'Person or company' as 'to check'",
        unsure,
    )
    # fails, and so undoes the step, if any account kept an old word
    op.create_check_constraint(
        "ck_customer_accounts_status",
        _ACCOUNTS,
        f"status IN ({_STATUSES})",
        schema=_SCHEMA,
    )
    op.alter_column(_ACCOUNTS, "status", server_default="new", schema=_SCHEMA)

    _record(
        "customer_contacts",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("party_id", sa.Uuid(), nullable=False),
        _text("role_or_function", 120),
        _bool("emergency", False),
        _bool("may_act", False),
        _text("notes", None),
        _bool("active", True),
        _key("customer_contacts", "account_id", _ACCOUNTS),
        _key("customer_contacts", "party_id", "parties"),
    )
    _index("customer_contacts", "account_id")
    _index("customer_contacts", "party_id")

    _record(
        "customer_contact_marks",
        sa.Column("contact_id", sa.Uuid(), nullable=False),
        _text("mark", 40, needed=True),
        _moment("confirmed_at"),
        sa.Column("confirmed_by", sa.Uuid()),
        _key("customer_contact_marks", "contact_id", "customer_contacts"),
        sa.UniqueConstraint(
            "tenant_id", "contact_id", "mark", name="uq_contact_marks_once"
        ),
    )
    _index("customer_contact_marks", "contact_id")

    _record(
        "customer_addresses",
        sa.Column("account_id", sa.Uuid(), nullable=False),
        _text("use_code", 24, needed=True),
        _bool("main", False),
        _text("label", 80),
        sa.Column("area_id", sa.Uuid(), nullable=False),
        _moment("area_checked_at"),
        sa.Column("area_checked_by", sa.Uuid()),
        _text("house_number", 40),
        _text("street", 200, needed=True),
        _text("directions", 400),
        _text("postcode", 20),
        sa.Column("latitude", sa.Numeric(9, 6)),
        sa.Column("longitude", sa.Numeric(9, 6)),
        _text("old_address", None),
        _bool("in_use", True),
        _key("customer_addresses", "account_id", _ACCOUNTS),
        _key("customer_addresses", "area_id", "places"),
        sa.CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL) AND "
            "(latitude IS NULL OR latitude BETWEEN -90 AND 90) AND "
            "(longitude IS NULL OR longitude BETWEEN -180 AND 180)",
            name="ck_customer_addresses_pin",
        ),
    )
    _index("customer_addresses", "account_id")
    _index("customer_addresses", "area_id")
    op.create_index(
        "uq_customer_addresses_main",
        "customer_addresses",
        ["tenant_id", "account_id", "use_code"],
        unique=True,
        postgresql_where=sa.text("main AND in_use"),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    for table in (
        "customer_addresses",
        "customer_contact_marks",
        "customer_contacts",
    ):
        op.drop_table(table, schema=_SCHEMA)
    op.drop_constraint(
        "ck_customer_accounts_status", _ACCOUNTS, type_="check", schema=_SCHEMA
    )
    bind = op.get_bind()
    back = {new: old for old, new in _STATUS_WORDS.items()}
    # a Blocked or Disabled account has no old word: the check below refuses
    for tenant_id in _each_tenant(bind):
        _words(bind, tenant_id, back)
    op.alter_column(_ACCOUNTS, "status", server_default="PROSPECT", schema=_SCHEMA)
    op.create_check_constraint(
        "ck_customer_accounts_status",
        _ACCOUNTS,
        "status IN ('PROSPECT', 'ACTIVE', 'SUSPENDED', 'CLOSED')",
        schema=_SCHEMA,
    )
    op.drop_index("ix_customer_accounts_party_id", _ACCOUNTS, schema=_SCHEMA)
    op.drop_constraint(
        "fk_customer_accounts_party_id", _ACCOUNTS, type_="foreignkey", schema=_SCHEMA
    )
    op.drop_constraint(
        "ck_customer_accounts_category", _ACCOUNTS, type_="check", schema=_SCHEMA
    )
    # the persons and companies made above stay: they are identity, not this table
    for name in (
        *_FLAGS,
        "category",
        "kind_to_check",
        "customer_since",
        "party_id",
    ):
        op.drop_column(_ACCOUNTS, name, schema=_SCHEMA)
