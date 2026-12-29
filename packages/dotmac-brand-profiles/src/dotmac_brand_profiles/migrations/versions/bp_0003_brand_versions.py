"""Brand versions: tenant brand values move into an append-only history.

Tenant plane only (the platform plane keeps its present shape).

`mod_brand.brand_profile_versions` holds one COMPLETE brand state per save, with
its version, start time, person and reason. The app roles may insert and read,
never update or delete; tenant row rules are enabled AND forced. It becomes the
only home of tenant brand values: this step copies every existing profile in as
version 1 and drops the old value columns in the same transaction. The profile
row keeps only its identity, scope, state and the current version number.

One active profile per scope is now enforced by PostgreSQL (two partial unique
indexes; a tenant-wide scope has a NULL scope id, so it needs its own). If the
data already breaks that, this step REFUSES and changes nothing: nobody should
decide in a migration which of two active brands is the real one.

FORCE row security filters the table owner (which migrations run as) to zero
rows, so the copy and the checks run with FORCE switched off under an exclusive
lock and it is switched back on before the step ends.

Revision ID: bp_0003_brand_versions
Revises: bp_0002_tagline
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "bp_0003_brand_versions"
down_revision = "bp_0002_tagline"
branch_labels = None
depends_on = None

_HEAD = "mod_brand.brand_profiles"
_VERSIONS = "mod_brand.brand_profile_versions"

# (name, type) of every value column that moves; display_name is NOT NULL.
_VALUE_COLUMNS: tuple[tuple[str, sa.types.TypeEngine], ...] = (  # type: ignore[type-arg]
    ("display_name", sa.String(length=160)),
    ("product_name", sa.String(length=160)),
    ("tagline", sa.String(length=255)),
    ("legal_name", sa.String(length=200)),
    ("legal_address", postgresql.JSONB()),
    ("primary_hex", sa.String(length=7)),
    ("accent_hex", sa.String(length=7)),
    ("logo_file_ref", sa.String(length=200)),
    ("dark_logo_file_ref", sa.String(length=200)),
    ("icon_file_ref", sa.String(length=200)),
    ("support_email", sa.String(length=255)),
    ("support_phone", sa.String(length=40)),
    ("support_url", sa.String(length=512)),
    ("sender_email", sa.String(length=255)),
    ("sender_name", sa.String(length=160)),
    ("enabled_surfaces", postgresql.JSONB()),
    ("default_locale", sa.String(length=35)),
    ("default_timezone", sa.String(length=64)),
    ("mobile_build_profile_ref", sa.String(length=200)),
    ("locked_fields", postgresql.JSONB()),
)
_NAMES = ", ".join(name for name, _ in _VALUE_COLUMNS)


def _quiet_owner() -> None:
    op.execute(
        "SET LOCAL lock_timeout = '5s'; SET LOCAL statement_timeout = '120s'; "
        f"LOCK TABLE {_HEAD} IN ACCESS EXCLUSIVE MODE"
    )
    op.execute(f"ALTER TABLE {_HEAD} NO FORCE ROW LEVEL SECURITY")


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("brand_profiles"):
        return
    bind = op.get_bind()
    _quiet_owner()

    clashes = bind.execute(
        sa.text(
            "SELECT count(*) FROM (SELECT 1 FROM mod_brand.brand_profiles "
            "WHERE status = 'active' GROUP BY tenant_id, scope_type, scope_id "
            "HAVING count(*) > 1) AS clashes"
        )
    ).scalar_one()
    if clashes:
        raise RuntimeError(
            f"cannot apply bp_0003: {clashes} scope(s) hold more than one active "
            "brand profile; retire the extras first, then run again"
        )

    op.create_unique_constraint(
        "uq_brand_profiles_tenant_id_id",
        "brand_profiles",
        ["tenant_id", "id"],
        schema="mod_brand",
    )
    op.create_table(
        "brand_profile_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("profile_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("saved_by", sa.String(length=200), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        *(
            sa.Column(name, kind, nullable=name != "display_name")
            for name, kind in _VALUE_COLUMNS
        ),
        sa.UniqueConstraint(
            "tenant_id", "profile_id", "version", name="uq_brand_profile_versions"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "profile_id"],
            ["mod_brand.brand_profiles.tenant_id", "mod_brand.brand_profiles.id"],
            name="fk_brand_profile_versions_profile",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("version >= 1", name="ck_brand_profile_versions_version"),
        schema="mod_brand",
    )
    op.create_index(
        "ix_brand_profile_versions_tenant_id",
        "brand_profile_versions",
        ["tenant_id"],
        schema="mod_brand",
    )
    op.create_index(
        "ix_brand_profile_versions_profile_id",
        "brand_profile_versions",
        ["profile_id"],
        schema="mod_brand",
    )

    # Copy every existing profile in as version 1, then reset its counter.
    op.execute(
        f"INSERT INTO {_VERSIONS} "  # noqa: S608 -- closed constant column list
        "(id, tenant_id, profile_id, version, started_at, saved_by, reason, "
        f"status, {_NAMES}) "
        "SELECT gen_random_uuid(), tenant_id, id, 1, updated_at, "
        "'migration:bp_0003', 'copied from brand_profiles by bp_0003', "
        f"status, {_NAMES} FROM {_HEAD}"
    )
    op.execute(f"UPDATE {_HEAD} SET record_version = 1")  # noqa: S608

    for name, _ in _VALUE_COLUMNS:
        op.drop_column("brand_profiles", name, schema="mod_brand")

    op.drop_constraint(
        "uq_brand_profiles_tenant_scope_code",
        "brand_profiles",
        schema="mod_brand",
        type_="unique",
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_brand_profiles_one_active_scoped "
        "ON mod_brand.brand_profiles (tenant_id, scope_type, scope_id) "
        "WHERE status = 'active' AND scope_id IS NOT NULL"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_brand_profiles_one_active_tenantwide "
        "ON mod_brand.brand_profiles (tenant_id, scope_type) "
        "WHERE status = 'active' AND scope_id IS NULL"
    )

    # Tenant row rules on the history: enabled AND forced, policy in this step.
    op.execute(f"ALTER TABLE {_VERSIONS} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_VERSIONS} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY brand_profile_versions_tenant_isolation ON {_VERSIONS} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    # Append-only: insert and read, never update or delete.
    op.execute(f"REVOKE ALL ON {_VERSIONS} FROM PUBLIC")
    op.execute(f"GRANT SELECT, INSERT ON {_VERSIONS} TO app_user")
    op.execute(f"GRANT SELECT, INSERT ON {_VERSIONS} TO app_admin")
    op.execute(f"ALTER TABLE {_HEAD} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("brand_profiles"):
        return
    bind = op.get_bind()
    _quiet_owner()
    op.execute(f"ALTER TABLE {_VERSIONS} NO FORCE ROW LEVEL SECURITY")
    if bind.execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM mod_brand.brand_profile_versions "
            "WHERE version > 1)"
        )
    ).scalar_one():
        raise RuntimeError(
            "cannot downgrade bp_0003: the brand history holds saved versions "
            "that the old table cannot keep"
        )
    for name, kind in _VALUE_COLUMNS:
        op.add_column(
            "brand_profiles", sa.Column(name, kind, nullable=True), schema="mod_brand"
        )
    sets = ", ".join(f"{name} = v.{name}" for name, _ in _VALUE_COLUMNS)
    op.execute(
        f"UPDATE {_HEAD} AS h SET {sets} FROM {_VERSIONS} AS v "  # noqa: S608
        "WHERE v.profile_id = h.id AND v.version = h.record_version"
    )
    op.alter_column(
        "brand_profiles", "display_name", nullable=False, schema="mod_brand"
    )
    op.execute("DROP INDEX mod_brand.uq_brand_profiles_one_active_scoped")
    op.execute("DROP INDEX mod_brand.uq_brand_profiles_one_active_tenantwide")
    op.create_unique_constraint(
        "uq_brand_profiles_tenant_scope_code",
        "brand_profiles",
        ["tenant_id", "scope_type", "scope_id", "profile_code"],
        schema="mod_brand",
    )
    op.execute(
        f"DROP POLICY IF EXISTS brand_profile_versions_tenant_isolation ON {_VERSIONS}"
    )
    op.drop_table("brand_profile_versions", schema="mod_brand")
    op.drop_constraint(
        "uq_brand_profiles_tenant_id_id",
        "brand_profiles",
        schema="mod_brand",
        type_="unique",
    )
    op.execute(f"ALTER TABLE {_HEAD} FORCE ROW LEVEL SECURITY")
