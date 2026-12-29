"""File layouts, their published versions and who saw them.

Forced row security. A published version cannot be changed or removed, except
together with its tenant; the application's logins may only add one.

Revision ID: rp_0009_file_layouts
Revises: rp_0008_export_note
"""

from __future__ import annotations

from alembic import op

revision = "rp_0009_file_layouts"
down_revision = "rp_0008_export_note"
branch_labels = None
depends_on = None
S = "mod_reporting"
TABLES = ("file_layouts", "file_layout_versions", "file_layout_seen")

_COMMON = """
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES public.tenants(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
"""


def upgrade() -> None:
    op.execute(f"""CREATE TABLE {S}.file_layouts ({_COMMON}
        code varchar(120) NOT NULL,
        name varchar(120),
        data varchar(120) NOT NULL,
        draft jsonb NOT NULL,
        previewed_sha varchar(64),
        CONSTRAINT uq_file_layouts_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_file_layouts_code UNIQUE (tenant_id, code)
    )""")
    op.execute(
        f"CREATE UNIQUE INDEX uq_file_layouts_live_name "
        f"ON {S}.file_layouts (tenant_id, lower(name))"
    )
    op.execute(f"""CREATE TABLE {S}.file_layout_versions ({_COMMON}
        layout_id uuid NOT NULL,
        version integer NOT NULL,
        spec jsonb NOT NULL,
        sha256 varchar(64) NOT NULL,
        published_by uuid NOT NULL,
        published_at timestamptz NOT NULL,
        loaded boolean NOT NULL,
        CONSTRAINT uq_file_layout_versions_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_file_layout_versions_number
            UNIQUE (tenant_id, layout_id, version),
        CONSTRAINT ck_file_layout_versions_number CHECK (version >= 1),
        CONSTRAINT fk_file_layout_versions_layout FOREIGN KEY (tenant_id, layout_id)
            REFERENCES {S}.file_layouts (tenant_id, id)
    )""")
    op.execute(f"""CREATE TABLE {S}.file_layout_seen ({_COMMON}
        layout_id uuid NOT NULL,
        version integer NOT NULL,
        person_id uuid NOT NULL,
        seen_at timestamptz NOT NULL,
        CONSTRAINT uq_file_layout_seen_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_file_layout_seen_once
            UNIQUE (tenant_id, layout_id, version, person_id),
        CONSTRAINT fk_file_layout_seen_layout FOREIGN KEY (tenant_id, layout_id)
            REFERENCES {S}.file_layouts (tenant_id, id)
    )""")
    op.execute(f"""
    CREATE FUNCTION {S}.rp_layout_version_guard() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            IF NOT EXISTS (SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id) THEN
                RETURN OLD;  -- removed together with its tenant
            END IF;
        END IF;
        RAISE EXCEPTION 'a published layout version cannot be changed';
    END $$""")  # noqa: S608
    op.execute(
        f"CREATE TRIGGER rp_file_layout_versions_frozen BEFORE UPDATE OR DELETE "
        f"ON {S}.file_layout_versions FOR EACH ROW "
        f"EXECUTE FUNCTION {S}.rp_layout_version_guard()"
    )
    op.execute(
        f"CREATE TRIGGER rp_file_layout_versions_kept BEFORE TRUNCATE "
        f"ON {S}.file_layout_versions FOR EACH STATEMENT "
        f"EXECUTE FUNCTION {S}.rp_layout_version_guard()"
    )
    for table in TABLES:
        op.execute(f"ALTER TABLE {S}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {S}.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {S}.{table} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id())"
        )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE ON {S}.file_layouts TO app_user, app_admin"
    )
    for table in ("file_layout_versions", "file_layout_seen"):
        op.execute(f"GRANT SELECT, INSERT ON {S}.{table} TO app_user, app_admin")


def downgrade() -> None:
    bind = op.get_bind()
    # Forced row security would hide every row from the check.
    for table in TABLES:
        op.execute(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
    for table in TABLES:
        if bind.exec_driver_sql(f"SELECT 1 FROM {S}.{table} LIMIT 1").first():  # noqa: S608
            raise RuntimeError(f"{table} holds rows; not removed")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE {S}.{table}")
    op.execute(f"DROP FUNCTION {S}.rp_layout_version_guard()")
