"""Staff sign-in through another provider: how a session began, the link behind a
waiting code, what a waiting answer is for, the switch per connection, and one
identity per person and connection among those that are on.

Revision ID: 0076_staff_outside_sign_in
Revises: 0073_calendar_retired
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0076_staff_outside_sign_in"
down_revision = "0073_calendar_retired"
branch_labels = None
depends_on = None

_TABLE = "staff_sign_in_connections"
_ONE = "uq_external_identity_bindings_tenant_provider_party"
_WAITING = "external_sign_in_states"


def _waiting_columns() -> tuple[sa.Column, ...]:
    return (
        sa.Column("purpose", sa.String(16), server_default="sign_in", nullable=False),
        sa.Column("party_id", sa.Uuid(), nullable=True),
        sa.Column("session_id", sa.Uuid(), nullable=True),
        sa.Column("connection_code", sa.String(80), server_default="", nullable=False),
        sa.Column("issuer", sa.String(512), nullable=True),
        sa.Column("subject", sa.String(255), nullable=True),
        sa.Column("shown", sa.String(400), nullable=True),
    )


def upgrade() -> None:
    op.add_column("auth_sessions", sa.Column("began", sa.String(16), nullable=True))
    op.add_column(
        "second_step_tickets", sa.Column("binding_id", sa.Uuid(), nullable=True)
    )
    for column in _waiting_columns():
        op.add_column(_WAITING, column)
    op.execute(f"GRANT UPDATE ON public.{_WAITING} TO app_user")
    op.drop_constraint(_ONE, "external_identity_bindings", type_="unique")
    op.create_index(
        _ONE,
        "external_identity_bindings",
        ["tenant_id", "provider_binding", "party_id"],
        unique=True,
        postgresql_where=sa.text("is_active"),
    )
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                name,
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            )
            for name in ("created_at", "updated_at")
        ),
        sa.Column("code", sa.String(80), nullable=False),
        sa.Column("is_on", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("changed_by", sa.Uuid(), nullable=True),
        sa.Column("claim_name", sa.String(64), server_default="", nullable=False),
        sa.Column("claim_value", sa.String(200), server_default="", nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_staff_sign_in_connections"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
    )
    op.execute(f"ALTER TABLE public.{_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON public.{_TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON public.{_TABLE} TO app_user")


def downgrade() -> None:
    op.drop_table(_TABLE)
    op.drop_index(_ONE, "external_identity_bindings")
    # fails, on purpose, where a person has a put-off link and a new one
    op.create_unique_constraint(
        _ONE,
        "external_identity_bindings",
        ["tenant_id", "provider_binding", "party_id"],
    )
    op.execute(f"REVOKE UPDATE ON public.{_WAITING} FROM app_user")
    for column in reversed(_waiting_columns()):
        op.drop_column(_WAITING, column.name)
    op.drop_column("second_step_tickets", "binding_id")
    op.drop_column("auth_sessions", "began")
