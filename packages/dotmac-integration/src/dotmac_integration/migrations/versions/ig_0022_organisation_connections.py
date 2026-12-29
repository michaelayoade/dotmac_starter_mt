"""An organisation's connections and their passwords, beside the platform's.

Four tables under forced row security, each row tied to one organisation and
every child key composite with it. NEW RIGHTS: ``app_user`` gets USAGE on
``mod_intg`` and SELECT/INSERT/UPDATE on these four tables (on revisions UPDATE
of the two validation columns only; DELETE on none), and nothing on any table
that existed before. Secrets stay sealed, under ``app_key_guard``. Going back is
refused while an organisation's row exists.

Revision ID: ig_0022_organisations
Revises: ig_0021_platform_settings
Create Date: 2026-12-24
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "ig_0022_organisations"
down_revision = "ig_0021_platform_settings"
branch_labels = None

# The roles and the key guard are verified by earlier revisions.
COMMON_REQUIRES = ("tenant_scope_catalog.v1", "tenant_audit_log.v1")
TENANT_REQUIRES: tuple[str, ...] = ()
PLATFORM_REQUIRES: tuple[str, ...] = ()
REQUIRES = COMMON_REQUIRES + TENANT_REQUIRES + PLATFORM_REQUIRES
depends_on = resolve_depends_on(COMMON_REQUIRES)

_SCHEMA = "mod_intg"
_INSTALLATIONS = "tenant_connector_installations"
_REVISIONS = "tenant_connector_config_revisions"
_BINDINGS = "tenant_capability_bindings"
_SECRETS = "tenant_connector_secrets"
_TABLES = (_INSTALLATIONS, _REVISIONS, _BINDINGS, _SECRETS)
_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _own_columns() -> list[sa.Column[Any]]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
    ]


def _stamp(name: str) -> sa.Column[Any]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def _of_tenant(prefix: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id"],
        ["public.tenants.id"],
        ondelete="CASCADE",
        name=f"fk_{prefix}_tenant",
    )


def _of_installation(prefix: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "installation_id"],
        [
            f"{_SCHEMA}.{_INSTALLATIONS}.tenant_id",
            f"{_SCHEMA}.{_INSTALLATIONS}.id",
        ],
        ondelete="CASCADE",
        name=f"fk_{prefix}_installation",
    )


def _installations() -> None:
    op.create_table(
        _INSTALLATIONS,
        *_own_columns(),
        sa.Column("connector_key", sa.String(120), nullable=False),
        sa.Column("connector_version", sa.String(32), nullable=False),
        sa.Column("spi_range", sa.String(64), nullable=False),
        sa.Column("manifest_digest", sa.String(64), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column(
            "environment", sa.String(24), nullable=False, server_default="production"
        ),
        sa.Column("state", sa.String(24), nullable=False, server_default="draft"),
        sa.Column("state_reason", sa.Text(), nullable=True),
        sa.Column("current_config_revision_id", sa.Uuid(), nullable=True),
        sa.Column("validated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(160), nullable=True),
        sa.Column("updated_by", sa.String(160), nullable=True),
        _stamp("created_at"),
        _stamp("updated_at"),
        _of_tenant("tenant_installations"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_tenant_installations_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "connector_key",
            "name",
            name="uq_tenant_installations_key_name",
        ),
        sa.CheckConstraint(
            "state IN ('draft', 'validating', 'enabled', 'disabled', "
            "'quarantined', 'retired')",
            name="ck_tenant_installations_state",
        ),
        sa.CheckConstraint(
            "environment IN ('production', 'sandbox', 'test')",
            name="ck_tenant_installations_environment",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_tenant_installations_key_state",
        _INSTALLATIONS,
        ["tenant_id", "connector_key", "state"],
        schema=_SCHEMA,
    )


def _revisions() -> None:
    op.create_table(
        _REVISIONS,
        *_own_columns(),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("schema_version", sa.String(32), nullable=False),
        sa.Column("config_json", _JSON, nullable=False),
        sa.Column("network_targets_json", _JSON, nullable=True),
        sa.Column("secret_refs", _JSON, nullable=False),
        sa.Column("config_digest", sa.String(64), nullable=False),
        sa.Column(
            "validation_status",
            sa.String(24),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("validation_errors", _JSON, nullable=True),
        sa.Column("created_by", sa.String(160), nullable=True),
        _stamp("created_at"),
        _of_tenant("tenant_revisions"),
        _of_installation("tenant_revisions"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_tenant_revisions_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "installation_id",
            "revision",
            name="uq_tenant_revisions_number",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "installation_id",
            "config_digest",
            name="uq_tenant_revisions_digest",
        ),
        sa.CheckConstraint(
            "validation_status IN ('pending', 'valid', 'invalid')",
            name="ck_tenant_revisions_validation",
        ),
        sa.CheckConstraint("revision >= 1", name="ck_tenant_revisions_revision"),
        schema=_SCHEMA,
    )
    op.create_foreign_key(
        "fk_tenant_installations_current_revision",
        _INSTALLATIONS,
        _REVISIONS,
        ["tenant_id", "current_config_revision_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
    )


def _bindings() -> None:
    op.create_table(
        _BINDINGS,
        *_own_columns(),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("capability_id", sa.String(160), nullable=False),
        sa.Column("ingress_endpoint_key", sa.String(64), nullable=True),
        sa.Column("state", sa.String(24), nullable=False, server_default="disabled"),
        sa.Column("scope_json", _JSON, nullable=True),
        sa.Column("policy_json", _JSON, nullable=True),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(160), nullable=True),
        sa.Column("updated_by", sa.String(160), nullable=True),
        _stamp("created_at"),
        _stamp("updated_at"),
        _of_tenant("tenant_bindings"),
        _of_installation("tenant_bindings"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_tenant_bindings_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "installation_id",
            "capability_id",
            name="uq_tenant_bindings_installation_capability",
        ),
        sa.CheckConstraint(
            "state IN ('disabled', 'enabled')", name="ck_tenant_bindings_state"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_tenant_bindings_capability_state",
        _BINDINGS,
        ["tenant_id", "capability_id", "state"],
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_tenant_bindings_ingress_endpoint",
        _BINDINGS,
        ["tenant_id", "ingress_endpoint_key"],
        unique=True,
        schema=_SCHEMA,
    )


def _secrets() -> None:
    op.create_table(
        _SECRETS,
        *_own_columns(),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("network_targets_json", sa.JSON(), nullable=True),
        sa.Column("sealed_value", sa.Text(), nullable=False),
        _stamp("created_at"),
        _of_tenant("tenant_connector_secrets"),
        _of_installation("tenant_connector_secrets"),
        sa.UniqueConstraint(
            "tenant_id",
            "installation_id",
            "name",
            name="uq_tenant_connector_secrets_name",
        ),
        sa.CheckConstraint(
            "sealed_value LIKE 'sealed:v1:%'",
            name="ck_tenant_connector_secrets_sealed",
        ),
        schema=_SCHEMA,
    )
    op.execute(
        "CREATE TRIGGER app_key_guard BEFORE INSERT OR UPDATE ON "
        "mod_intg.tenant_connector_secrets "
        "FOR EACH ROW EXECUTE FUNCTION public.app_key_guard('sealed_value');"
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    _installations()
    _revisions()
    _bindings()
    _secrets()
    op.execute("GRANT USAGE ON SCHEMA mod_intg TO app_user;")
    for table in _TABLES:
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"""
            CREATE POLICY {table}_tenant_isolation ON {_SCHEMA}.{table}
                USING (tenant_id = public.app_current_tenant_id())
                WITH CHECK (tenant_id = public.app_current_tenant_id());
            """
        )
        op.execute(f"REVOKE ALL ON {_SCHEMA}.{table} FROM PUBLIC;")
        op.execute(f"REVOKE ALL ON {_SCHEMA}.{table} FROM platform_api;")
        op.execute(f"REVOKE ALL ON {_SCHEMA}.{table} FROM app_user;")
        op.execute(f"GRANT SELECT, INSERT ON {_SCHEMA}.{table} TO app_user;")
        # A revision is immutable except for what validating it found.
        changeable = (
            " (validation_status, validation_errors)" if table == _REVISIONS else ""
        )
        op.execute(f"GRANT UPDATE{changeable} ON {_SCHEMA}.{table} TO app_user;")
        op.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_SCHEMA}.{table} TO app_admin;"
        )


def _refuse_while_filled() -> None:
    """Dropping these tables would delete connections and passwords for good.

    Row security is forced, so it is lifted first: otherwise a login without
    BYPASSRLS would see the tables as empty. A refusal undoes that too.
    """
    op.execute(
        """
        DO $$
        DECLARE
            name text;
            found boolean;
            filled text[] := '{}';
        BEGIN
            FOREACH name IN ARRAY ARRAY[
                'tenant_connector_installations',
                'tenant_connector_config_revisions',
                'tenant_capability_bindings',
                'tenant_connector_secrets'
            ] LOOP
                EXECUTE 'ALTER TABLE mod_intg.' || quote_ident(name)
                    || ' NO FORCE ROW LEVEL SECURITY';
                EXECUTE 'SELECT EXISTS (SELECT 1 FROM mod_intg.'
                    || quote_ident(name) || ')' INTO found;
                IF found THEN
                    filled := filled || name;
                END IF;
            END LOOP;
            IF cardinality(filled) > 0 THEN
                RAISE EXCEPTION 'ig_0022 downgrade refuses while organisation '
                    'rows exist in: %', array_to_string(filled, ', ');
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    _refuse_while_filled()
    op.drop_constraint(
        "fk_tenant_installations_current_revision",
        _INSTALLATIONS,
        schema=_SCHEMA,
        type_="foreignkey",
    )
    for table in reversed(_TABLES):
        op.drop_table(table, schema=_SCHEMA)
    op.execute("REVOKE USAGE ON SCHEMA mod_intg FROM app_user;")
