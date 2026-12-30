"""Which modules are on, and the guard their tables share (``removal.py``).

``dotmac_refuse_new_work(module[, column, running statuses...])`` refuses a new
row, and setting an ended row running again, unless the module is on. A module
without a row is refused too.

Revision ID: 0051_module_states
Revises: 0050_places
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0051_module_states"
down_revision = "0050_places"
branch_labels = None
depends_on = None


_GUARD = """
CREATE FUNCTION public.dotmac_refuse_new_work() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
DECLARE
    now_state text;
    running text[];
BEGIN
    SELECT state INTO now_state FROM public.module_states WHERE module = TG_ARGV[0];
    IF now_state = 'on' THEN
        RETURN NEW;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        running := TG_ARGV[2:TG_NARGS - 1];
        IF NOT (to_jsonb(NEW) ->> TG_ARGV[1] = ANY (running))
           OR to_jsonb(OLD) ->> TG_ARGV[1] = ANY (running) THEN
            RETURN NEW;
        END IF;
    END IF;
    RAISE EXCEPTION 'module % takes no new work', TG_ARGV[0]
        USING ERRCODE = 'check_violation';
END
$fn$
"""


def upgrade() -> None:
    op.create_table(
        "module_states",
        sa.Column("module", sa.Text(), nullable=False),
        sa.Column("schema_name", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), server_default="on", nullable=False),
        sa.Column(
            "changed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "state IN ('on', 'closing', 'off')", name="ck_module_states_state"
        ),
        sa.PrimaryKeyConstraint("module"),
    )
    op.execute("REVOKE ALL ON public.module_states FROM PUBLIC")
    op.execute("GRANT SELECT ON public.module_states TO app_user")
    op.execute(_GUARD)


def downgrade() -> None:
    op.execute("DROP FUNCTION public.dotmac_refuse_new_work()")
    op.drop_table("module_states")
