"""A published template version is never changed or removed by itself.

Revision ID: ts_0009_published_fixed
Revises: ts_0008_rule_groups
Create Date: 2026-12-27

"Published" is ``published_at`` set. Such a row refuses every change of its
content, and removal while its template still stands (removing a whole
template removes its versions with it, as before).
"""

from __future__ import annotations

from alembic import op

revision = "ts_0009_published_fixed"
down_revision = "ts_0008_rule_groups"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tstudio"


def upgrade() -> None:
    op.execute(
        f"""
        CREATE FUNCTION {_SCHEMA}.published_version_fixed() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
            IF OLD.published_at IS NULL THEN
                RETURN COALESCE(NEW, OLD);
            END IF;
            IF TG_OP = 'DELETE' THEN
                IF EXISTS (
                    SELECT 1 FROM {_SCHEMA}.templates t
                    WHERE t.tenant_id = OLD.tenant_id AND t.id = OLD.template_id
                ) THEN
                    RAISE EXCEPTION 'a published template version is not removed';
                END IF;
                RETURN OLD;
            END IF;
            -- the whole row, so a column added later is covered by itself
            IF to_jsonb(NEW) - 'updated_at' IS DISTINCT FROM
               to_jsonb(OLD) - 'updated_at'
            THEN
                RAISE EXCEPTION 'a published template version is not changed';
            END IF;
            RETURN NEW;
        END;
        $$
        """  # noqa: S608
    )
    op.execute(
        f"CREATE TRIGGER published_version_fixed "
        f"BEFORE UPDATE OR DELETE ON {_SCHEMA}.template_versions "
        f"FOR EACH ROW EXECUTE FUNCTION {_SCHEMA}.published_version_fixed()"
    )


def downgrade() -> None:
    op.execute(f"DROP TRIGGER published_version_fixed ON {_SCHEMA}.template_versions")
    op.execute(f"DROP FUNCTION {_SCHEMA}.published_version_fixed()")
