"""Processes: settings, versioned definitions, runs and steps (tenant plane).

A tenant approval request now points to a policy revision OR a published
process definition, never both. Votes stay in `approval_decisions`. The control
plane is untouched.

Published definitions are fixed in the database too: restrictive row policies
let the online roles change or delete drafts only.

The vote's foreign key to its request (`ap_0001`) omitted `tenant_id`, so a
vote could point at another tenant's request. It is replaced here; upgrade
refuses while any such row exists. Platform votes have no tenant to add.

Downgrade refuses while any process run exists: dropping the tables would
destroy approval evidence and clearances.

Revision ID: ap_0006_processes
Revises: ap_0005_delegations
Create Date: 2026-12-22
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "ap_0006_processes"
down_revision = "ap_0005_delegations"
branch_labels = None
depends_on = None

MODULE_CODE = "approvals"
COMMON_REQUIRES: tuple[str, ...] = ()
TENANT_REQUIRES: tuple[str, ...] = ()
PLATFORM_REQUIRES: tuple[str, ...] = ()
REQUIRES = COMMON_REQUIRES + TENANT_REQUIRES + PLATFORM_REQUIRES

_SCHEMA = "mod_approvals"
_TABLES = {
    "process_settings": "SELECT, INSERT, UPDATE",
    # DELETE discards a draft; the row policy below keeps published versions.
    "process_definitions": "SELECT, INSERT, UPDATE, DELETE",
    "process_runs": "SELECT, INSERT, UPDATE",
    "process_run_steps": "SELECT, INSERT, UPDATE",
}


def _table(name: str, *items: Any) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *items,
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{name}_tenant",
        ),
        schema=_SCHEMA,
    )


def _definition_fk(name: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "definition_id"],
        [
            "mod_approvals.process_definitions.tenant_id",
            "mod_approvals.process_definitions.id",
        ],
        name=name,
    )


def _vote_request_fk(*columns: str) -> None:
    op.drop_constraint(
        "fk_approval_decisions_request",
        "approval_decisions",
        schema=_SCHEMA,
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_approval_decisions_request",
        "approval_decisions",
        "approval_requests",
        [*columns, "request_id"],
        [*columns, "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete="CASCADE",
    )


def _bind_votes_to_their_tenant() -> None:
    # app_admin bypasses RLS, so this sees every tenant's rows.
    op.execute(
        "LOCK TABLE mod_approvals.approval_requests, "
        "mod_approvals.approval_decisions IN SHARE ROW EXCLUSIVE MODE;"
    )
    crossing = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT count(*) FROM mod_approvals.approval_decisions d "
                "JOIN mod_approvals.approval_requests r ON r.id = d.request_id "
                "WHERE r.tenant_id <> d.tenant_id"
            )
        )
        .scalar_one()
    )
    if crossing:
        raise RuntimeError(
            f"cannot apply ap_0006: {crossing} approval decision(s) point at "
            "another tenant's request. Nothing was changed; have someone decide "
            "what those rows are before upgrading."
        )
    _vote_request_fk("tenant_id")


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    _bind_votes_to_their_tenant()

    _table(
        "process_settings",
        sa.Column("process_code", sa.String(120), nullable=False),
        sa.Column("approval_required", sa.Boolean(), nullable=False),
        sa.Column("allow_own_approval", sa.Boolean(), nullable=False),
        sa.Column("allow_repeat_approver", sa.Boolean(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=False),
        sa.UniqueConstraint(
            "tenant_id", "process_code", name="uq_process_settings_tenant_code"
        ),
    )
    _table(
        "process_definitions",
        sa.Column("process_code", sa.String(120), nullable=False),
        sa.Column("version", sa.Integer(), nullable=True),
        sa.Column("document", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("published_by", sa.Uuid(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "id", name="uq_process_definitions_tenant_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "process_code",
            "version",
            name="uq_process_definitions_version",
        ),
    )
    op.create_index(
        "uq_process_definitions_one_draft",
        "process_definitions",
        ["tenant_id", "process_code"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("version IS NULL"),
    )
    _table(
        "process_runs",
        sa.Column("process_code", sa.String(120), nullable=False),
        sa.Column("definition_id", sa.Uuid(), nullable=False),
        sa.Column("definition_version", sa.Integer(), nullable=False),
        sa.Column("subject_type", sa.String(120), nullable=False),
        sa.Column("subject_id", sa.String(200), nullable=False),
        sa.Column("content_digest", sa.String(71), nullable=False),
        sa.Column("command", sa.String(120), nullable=False),
        sa.Column("submitted_by", sa.Uuid(), nullable=False),
        sa.Column("own_people", sa.JSON(), nullable=False),
        sa.Column("approval_required", sa.Boolean(), nullable=False),
        sa.Column("allow_own_approval", sa.Boolean(), nullable=False),
        sa.Column("allow_repeat_approver", sa.Boolean(), nullable=False),
        sa.Column("facts", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("basis", sa.String(16), nullable=True),
        sa.Column("outcome_reason", sa.Text(), nullable=True),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("acted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("acted_by", sa.Uuid(), nullable=True),
        sa.Column("act_key", sa.String(200), nullable=True),
        sa.UniqueConstraint("tenant_id", "id", name="uq_process_runs_tenant_id"),
        sa.UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_process_runs_idempotency"
        ),
        _definition_fk("fk_process_runs_definition"),
    )
    op.create_index(
        "uq_process_runs_one_open",
        "process_runs",
        ["tenant_id", "process_code", "subject_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text(
            "state = 'open' OR (state = 'completed' AND acted_at IS NULL)"
        ),
    )
    op.create_index(
        "ix_process_runs_tenant_state",
        "process_runs",
        ["tenant_id", "state"],
        schema=_SCHEMA,
    )

    op.alter_column("approval_requests", "policy_code", nullable=True, schema=_SCHEMA)
    op.alter_column(
        "approval_requests", "policy_version", nullable=True, schema=_SCHEMA
    )
    op.add_column(
        "approval_requests",
        sa.Column("definition_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    op.create_check_constraint(
        "ck_approval_requests_one_basis",
        "approval_requests",
        "(policy_code IS NOT NULL AND policy_version IS NOT NULL "
        "AND definition_id IS NULL) OR (policy_code IS NULL "
        "AND policy_version IS NULL AND definition_id IS NOT NULL)",
        schema=_SCHEMA,
    )
    op.create_foreign_key(
        "fk_approval_requests_definition",
        "approval_requests",
        "process_definitions",
        ["tenant_id", "definition_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
    )

    _table(
        "process_run_steps",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("label", sa.String(200), nullable=False),
        sa.Column("assignees", sa.JSON(), nullable=False),
        sa.Column("how_many", sa.Integer(), nullable=False),
        sa.Column("due_in_days", sa.Integer(), nullable=True),
        sa.Column("due_on", sa.Date(), nullable=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=True),
        sa.Column("completed_by", sa.Uuid(), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.UniqueConstraint(
            "tenant_id", "run_id", "position", name="uq_process_run_steps_position"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            [
                "mod_approvals.process_runs.tenant_id",
                "mod_approvals.process_runs.id",
            ],
            ondelete="CASCADE",
            name="fk_process_run_steps_run",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            [
                "mod_approvals.approval_requests.tenant_id",
                "mod_approvals.approval_requests.id",
            ],
            name="fk_process_run_steps_request",
        ),
    )

    for table, privileges in _TABLES.items():
        op.execute(f"ALTER TABLE mod_approvals.{table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE mod_approvals.{table} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON mod_approvals.{table} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id());"
        )
        op.execute(
            f"GRANT {privileges} ON mod_approvals.{table} TO app_user, platform_api;"
        )
    op.execute(
        "CREATE POLICY process_definitions_published_fixed_update "
        "ON mod_approvals.process_definitions AS RESTRICTIVE FOR UPDATE "
        "USING (version IS NULL) WITH CHECK (true);"
    )
    op.execute(
        "CREATE POLICY process_definitions_published_fixed_delete "
        "ON mod_approvals.process_definitions AS RESTRICTIVE FOR DELETE "
        "USING (version IS NULL);"
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    # app_admin bypasses RLS, so this sees every tenant's rows. Locked before
    # the check so none can arrive between it and the DDL.
    op.execute(
        "LOCK TABLE mod_approvals.process_runs, mod_approvals.approval_requests "
        "IN ACCESS EXCLUSIVE MODE;"
    )
    held = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM mod_approvals.process_runs) "
                "OR EXISTS (SELECT 1 FROM mod_approvals.approval_requests "
                "WHERE definition_id IS NOT NULL)"
            )
        )
        .scalar_one()
    )
    if held:
        raise RuntimeError("cannot downgrade ap_0006: process runs exist")
    op.drop_table("process_run_steps", schema=_SCHEMA)
    op.drop_constraint(
        "fk_approval_requests_definition",
        "approval_requests",
        schema=_SCHEMA,
        type_="foreignkey",
    )
    op.drop_constraint(
        "ck_approval_requests_one_basis",
        "approval_requests",
        schema=_SCHEMA,
        type_="check",
    )
    op.drop_column("approval_requests", "definition_id", schema=_SCHEMA)
    op.alter_column("approval_requests", "policy_code", nullable=False, schema=_SCHEMA)
    op.alter_column(
        "approval_requests", "policy_version", nullable=False, schema=_SCHEMA
    )
    op.drop_table("process_runs", schema=_SCHEMA)
    op.drop_table("process_definitions", schema=_SCHEMA)
    op.drop_table("process_settings", schema=_SCHEMA)
    _vote_request_fk()
