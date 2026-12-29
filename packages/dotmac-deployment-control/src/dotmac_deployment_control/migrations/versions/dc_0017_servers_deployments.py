"""Servers, deployments and steps; an environment names its server.

`deployment_targets` keeps its name, rows and ids and gains `server_id`. Nothing
else that exists is changed or dropped: the tables the old code wrote stay until
`dc_0018`.

The database, and not only the service, holds three rules:

- one active deployment per environment (partial unique index);
- an order number is unique per server, never changes once given, and a
  server's counter never goes back;
- what an order says is fixed, steps are append-only, and no server or
  deployment row is deleted.

Platform plane: no tenant column, so isolation is by grant. `app_user` is
revoked; `platform_api` cannot delete.

Downgrade refuses once a server or a deployment exists: the history of what was
ordered, and the numbers already used, would be lost.

Revision ID: dc_0017_servers_deployments
Revises: dc_0016_controller_key_nonreuse
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "dc_0017_servers_deployments"
down_revision = "dc_0016_controller_key_nonreuse"
branch_labels = None
depends_on = None

_SCHEMA = "mod_deploy"
_ACTIVE = "status IN ('ordered', 'running')"


def _uuid(name: str, *, nullable: bool = False) -> sa.Column[Any]:
    return sa.Column(name, postgresql.UUID(as_uuid=True), nullable=nullable)


def _moment(name: str, *, nullable: bool = True) -> sa.Column[Any]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _timestamps() -> tuple[sa.Column[Any], sa.Column[Any]]:
    return (
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )


def upgrade() -> None:
    op.create_table(
        "servers",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("public_key", sa.String(512), nullable=True),
        sa.Column("key_fingerprint", sa.String(80), nullable=True),
        sa.Column("last_order_number", sa.BigInteger(), nullable=False),
        _moment("last_contact_at"),
        sa.Column("agent_version", sa.String(60), nullable=True),
        sa.Column("free_disk_bytes", sa.BigInteger(), nullable=True),
        sa.Column("free_memory_bytes", sa.BigInteger(), nullable=True),
        sa.Column("running_images", postgresql.JSONB(), nullable=True),
        sa.Column("record_version", sa.Integer(), nullable=False),
        *_timestamps(),
        sa.UniqueConstraint("key_fingerprint", name="uq_servers_key_fingerprint"),
        sa.CheckConstraint("last_order_number >= 0", name="ck_servers_order_number"),
        sa.CheckConstraint("record_version >= 1", name="ck_servers_record_version"),
        sa.CheckConstraint(
            "status <> 'active' OR public_key IS NOT NULL",
            name="ck_servers_active_needs_key",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_servers_live_name",
        "servers",
        ["name"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status <> 'removed'"),
    )

    op.add_column(
        "deployment_targets", _uuid("server_id", nullable=True), schema=_SCHEMA
    )
    op.create_foreign_key(
        "fk_deployment_targets_server",
        "deployment_targets",
        "servers",
        ["server_id"],
        ["id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete="RESTRICT",
    )

    op.create_table(
        "deployments",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False
        ),
        _uuid("target_id", nullable=True),
        _uuid("server_id"),
        sa.Column("operation", sa.String(24), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("order_number", sa.BigInteger(), nullable=True),
        sa.Column("image", sa.String(500), nullable=True),
        sa.Column("expected_running_image", sa.String(500), nullable=True),
        sa.Column("desired_revision", sa.Integer(), nullable=False),
        sa.Column("desired_spec", postgresql.JSONB(), nullable=False),
        _uuid("source_deployment_id", nullable=True),
        sa.Column("closes_app", sa.Boolean(), nullable=True),
        sa.Column("source_commit", sa.String(40), nullable=True),
        sa.Column("prepare_id", sa.String(64), nullable=True),
        sa.Column("backup_ref", sa.String(200), nullable=True),
        sa.Column("running_image", sa.String(500), nullable=True),
        sa.Column("result_code", sa.String(60), nullable=True),
        sa.Column("database_changed", sa.Boolean(), nullable=True),
        _moment("backup_at"),
        _moment("reopened_at"),
        sa.Column("measured", postgresql.JSONB(), nullable=True),
        sa.Column("free_bytes", sa.BigInteger(), nullable=True),
        sa.Column("requested_by", sa.String(200), nullable=True),
        sa.Column("ordered_by", sa.String(200), nullable=True),
        _moment("ordered_at"),
        _moment("not_after"),
        _moment("started_at"),
        _moment("finished_at"),
        sa.Column("record_version", sa.Integer(), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["target_id"], [f"{_SCHEMA}.deployment_targets.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["server_id"], [f"{_SCHEMA}.servers.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["source_deployment_id"],
            [f"{_SCHEMA}.deployments.id"],
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "server_id", "order_number", name="uq_deployments_server_order"
        ),
        sa.CheckConstraint(
            "(target_id IS NULL) = (operation = 'update_agent')",
            name="ck_deployments_target_or_agent",
        ),
        sa.CheckConstraint(
            "order_number IS NULL OR order_number >= 1",
            name="ck_deployments_order_number",
        ),
        sa.CheckConstraint(
            "status NOT IN ('ordered', 'running') OR order_number IS NOT NULL",
            name="ck_deployments_active_is_numbered",
        ),
        sa.CheckConstraint("record_version >= 1", name="ck_deployments_record_version"),
        schema=_SCHEMA,
    )
    op.add_column(
        "deployment_targets",
        sa.Column(
            "second_person", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema=_SCHEMA,
    )
    op.add_column(
        "deployment_targets",
        sa.Column(
            "confirm_minutes", sa.Integer(), nullable=False, server_default="0"
        ),
        schema=_SCHEMA,
    )
    for column in (
        _moment("sent_at"),
        sa.Column("database_state", sa.String(20), nullable=True),
        _moment("restore_loses_work_since"),
        sa.Column("confirm_seconds", sa.Integer(), nullable=True),
        _moment("confirm_by"),
        _moment("confirmed_at"),
    ):
        op.add_column("deployments", column, schema=_SCHEMA)

    op.create_index(
        "uq_deployments_active_target",
        "deployments",
        ["target_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text(_ACTIVE),
    )
    op.create_index(
        "uq_deployments_active_agent",
        "deployments",
        ["server_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("target_id IS NULL AND " + _ACTIVE),
    )
    op.create_index(
        "ix_deployments_target_created",
        "deployments",
        ["target_id", "created_at"],
        schema=_SCHEMA,
    )

    op.create_table(
        "deployment_steps",
        sa.Column(
            "id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False
        ),
        _uuid("deployment_id"),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        _moment("reported_at", nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["deployment_id"], [f"{_SCHEMA}.deployments.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint(
            "deployment_id", "name", "state", name="uq_deployment_steps_report"
        ),
        schema=_SCHEMA,
    )

    op.execute(
        """
        CREATE FUNCTION mod_deploy.refuse_rewrite() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% on mod_deploy.% is refused', TG_OP, TG_TABLE_NAME
                USING ERRCODE = 'restrict_violation';
        END $$;
        """
    )
    op.execute(
        """
        CREATE FUNCTION mod_deploy.guard_server() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.last_order_number < OLD.last_order_number THEN
                RAISE EXCEPTION 'a server''s order number never goes back'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF (OLD.public_key IS NOT NULL
                AND ROW(NEW.public_key, NEW.key_fingerprint)
                    IS DISTINCT FROM ROW(OLD.public_key, OLD.key_fingerprint))
               OR (OLD.status = 'removed' AND NEW.status <> 'removed')
            THEN
                RAISE EXCEPTION 'a server''s key and removal are final'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END $$;
        """
    )
    op.execute(
        """
        CREATE FUNCTION mod_deploy.guard_order() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            before jsonb;
            after jsonb;
            field text;
            unconfirmed boolean := OLD.status = 'succeeded'
                AND NEW.status = 'went_back' AND OLD.confirm_by IS NOT NULL
                AND OLD.confirmed_at IS NULL;
        BEGIN
            IF ROW(NEW.id, NEW.target_id, NEW.server_id, NEW.operation, NEW.image,
                   NEW.expected_running_image, NEW.desired_revision,
                   NEW.desired_spec, NEW.source_deployment_id, NEW.source_commit,
                   NEW.requested_by)
               IS DISTINCT FROM
               ROW(OLD.id, OLD.target_id, OLD.server_id, OLD.operation, OLD.image,
                   OLD.expected_running_image, OLD.desired_revision,
                   OLD.desired_spec, OLD.source_deployment_id, OLD.source_commit,
                   OLD.requested_by)
            THEN
                RAISE EXCEPTION 'what an order says cannot be changed'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            -- Written once, when the order starts or ends.
            before := to_jsonb(OLD);
            after := to_jsonb(NEW);
            FOREACH field IN ARRAY ARRAY[
                'order_number', 'ordered_at', 'ordered_by', 'not_after',
                'closes_app', 'prepare_id', 'backup_ref', 'backup_at',
                'reopened_at', 'running_image', 'result_code',
                'database_changed', 'measured', 'free_bytes', 'started_at',
                'finished_at', 'sent_at', 'database_state',
                'restore_loses_work_since', 'confirm_seconds', 'confirm_by',
                'confirmed_at'
            ] LOOP
                IF before -> field <> 'null'::jsonb
                   AND after -> field IS DISTINCT FROM before -> field
                   -- Gone back unconfirmed: what serves is the version before.
                   AND NOT (field = 'running_image' AND unconfirmed)
                THEN
                    RAISE EXCEPTION 'what an order says cannot be changed'
                        USING ERRCODE = 'restrict_violation';
                END IF;
            END LOOP;
            IF OLD.status IN ('succeeded', 'failed_unchanged', 'went_back',
                    'needs_choice', 'refused', 'cancelled', 'abandoned')
               AND NEW.status <> OLD.status
               AND NOT unconfirmed
            THEN
                RAISE EXCEPTION 'an ended order stays ended'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER servers_counter_guard BEFORE UPDATE ON mod_deploy.servers "
        "FOR EACH ROW EXECUTE FUNCTION mod_deploy.guard_server();"
    )
    op.execute(
        "CREATE TRIGGER deployments_order_guard BEFORE UPDATE ON "
        "mod_deploy.deployments FOR EACH ROW EXECUTE FUNCTION "
        "mod_deploy.guard_order();"
    )
    op.execute(
        "CREATE TRIGGER servers_no_delete BEFORE DELETE ON mod_deploy.servers "
        "FOR EACH ROW EXECUTE FUNCTION mod_deploy.refuse_rewrite();"
    )
    op.execute(
        "CREATE TRIGGER deployments_no_delete BEFORE DELETE ON "
        "mod_deploy.deployments FOR EACH ROW EXECUTE FUNCTION "
        "mod_deploy.refuse_rewrite();"
    )
    op.execute(
        "CREATE TRIGGER deployment_steps_append_only BEFORE UPDATE OR DELETE ON "
        "mod_deploy.deployment_steps FOR EACH ROW EXECUTE FUNCTION "
        "mod_deploy.refuse_rewrite();"
    )

    op.execute("GRANT SELECT, INSERT, UPDATE ON mod_deploy.servers TO platform_api;")
    op.execute("GRANT SELECT, INSERT, UPDATE ON mod_deploy.servers TO app_admin;")
    op.execute("REVOKE ALL ON mod_deploy.servers FROM app_user;")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_deploy.deployments TO platform_api;"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON mod_deploy.deployments TO app_admin;")
    op.execute("REVOKE ALL ON mod_deploy.deployments FROM app_user;")
    op.execute("GRANT SELECT, INSERT ON mod_deploy.deployment_steps TO platform_api;")
    op.execute("GRANT SELECT, INSERT ON mod_deploy.deployment_steps TO app_admin;")
    op.execute("REVOKE ALL ON mod_deploy.deployment_steps FROM app_user;")


def downgrade() -> None:
    op.execute(
        "LOCK TABLE mod_deploy.servers, mod_deploy.deployments "
        "IN ACCESS EXCLUSIVE MODE"
    )
    if (
        op.get_bind()
        .exec_driver_sql(
            "SELECT EXISTS (SELECT 1 FROM mod_deploy.servers) "
            "OR EXISTS (SELECT 1 FROM mod_deploy.deployments)"
        )
        .scalar_one()
    ):
        raise RuntimeError(
            "dc_0017_servers_deployments refuses to discard server or "
            "deployment history"
        )
    op.drop_table("deployment_steps", schema=_SCHEMA)
    op.drop_table("deployments", schema=_SCHEMA)
    op.drop_constraint(
        "fk_deployment_targets_server",
        "deployment_targets",
        schema=_SCHEMA,
        type_="foreignkey",
    )
    for name in ("server_id", "second_person", "confirm_minutes"):
        op.drop_column("deployment_targets", name, schema=_SCHEMA)
    op.drop_table("servers", schema=_SCHEMA)
    op.execute("DROP FUNCTION mod_deploy.guard_order()")
    op.execute("DROP FUNCTION mod_deploy.guard_server()")
    op.execute("DROP FUNCTION mod_deploy.refuse_rewrite()")
