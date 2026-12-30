"""A finished visit reviewed point by point; a follow-up tied to the first.

Additive. Numbered after wo_0009 and wo_0010 of heads not yet on this line: at
the join it went behind them.

Revision ID: wo_0011_review_follow_up
Revises: wo_0010_visit_payee_key
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "wo_0011_review_follow_up"
down_revision = "wo_0010_visit_payee_key"
branch_labels = None
depends_on = None

_SCHEMA = "mod_workorders"


def _isolate(table: str) -> None:
    name = f"{_SCHEMA}.{table}"
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_isolation ON {name} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO app_user")


def upgrade() -> None:
    op.add_column("work_orders", sa.Column("follows_id", sa.Uuid()), schema=_SCHEMA)
    op.create_foreign_key(
        "fk_work_orders_follows_id",
        "work_orders",
        "work_orders",
        ["tenant_id", "follows_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
    )
    op.execute(
        f"""
        CREATE TABLE {_SCHEMA}.review_points (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL,
            name varchar(200) NOT NULL,
            active boolean NOT NULL DEFAULT true,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_review_points_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_review_points_name UNIQUE (tenant_id, name),
            CONSTRAINT fk_review_points_tenant FOREIGN KEY (tenant_id)
                REFERENCES public.tenants (id) ON DELETE CASCADE
        );
        CREATE TABLE {_SCHEMA}.visit_reviews (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL,
            work_order_id uuid NOT NULL,
            line integer NOT NULL,
            point_id uuid NOT NULL,
            result varchar(24) NOT NULL,
            note varchar(500),
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_visit_reviews_tenant_id_id UNIQUE (tenant_id, id),
            CONSTRAINT uq_visit_reviews_line
                UNIQUE (tenant_id, work_order_id, line),
            CONSTRAINT uq_visit_reviews_point
                UNIQUE (tenant_id, work_order_id, point_id),
            CONSTRAINT ck_visit_reviews_result CHECK
                (result IN ('not_reviewed', 'met', 'not_met', 'not_applicable')),
            CONSTRAINT fk_visit_reviews_tenant FOREIGN KEY (tenant_id)
                REFERENCES public.tenants (id) ON DELETE CASCADE,
            CONSTRAINT fk_visit_reviews_work_order_id
                FOREIGN KEY (tenant_id, work_order_id)
                REFERENCES {_SCHEMA}.work_orders (tenant_id, id) ON DELETE CASCADE,
            CONSTRAINT fk_visit_reviews_point_id
                FOREIGN KEY (tenant_id, point_id)
                REFERENCES {_SCHEMA}.review_points (tenant_id, id) ON DELETE RESTRICT
        )
        """
    )
    for table in ("review_points", "visit_reviews"):
        _isolate(table)


def downgrade() -> None:
    op.drop_table("visit_reviews", schema=_SCHEMA)
    op.drop_table("review_points", schema=_SCHEMA)
    op.drop_constraint(
        "fk_work_orders_follows_id", "work_orders", schema=_SCHEMA, type_="foreignkey"
    )
    op.drop_column("work_orders", "follows_id", schema=_SCHEMA)
