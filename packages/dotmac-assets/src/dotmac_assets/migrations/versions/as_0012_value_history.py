"""Booked value history is not rewritten: later prices are rows of their own,
assessments and runs say when and by whom, and the database holds them.

Revision ID: as_0012_value_history
Revises: as_0011_no_written_off_state

Assessments booked before this had their kept figures rewritten by later prices;
they stay as they are and no rows are made up for them.
"""

from __future__ import annotations

from alembic import op

revision = "as_0012_value_history"
down_revision = "as_0011_no_written_off_state"
branch_labels = None
depends_on = None

_S = "mod_assets"
_CHANGES = f"{_S}.asset_cost_changes"
_VALUATIONS = f"{_S}.asset_valuations"
_RUNS = f"{_S}.write_off_runs"
_EVENTS = f"{_S}.asset_lifecycle_events"

#: A row in one of these states keeps every column; a booked one may only be
#: reversed.
_FROZEN = (
    ("asset_valuations", "'booked', 'reversed', 'cancelled'"),
    ("write_off_runs", "'booked', 'reversed', 'cancelled'"),
    ("asset_disposals", "'booked', 'completed', 'reversed'"),
)


def _trigger(name: str, table: str, when: str, body: str) -> None:
    op.execute(f"""CREATE FUNCTION {_S}.{name}() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            {body}
        END $$;""")
    op.execute(
        f"CREATE TRIGGER {name} BEFORE {when} ON {_S}.{table} "
        f"FOR EACH ROW EXECUTE FUNCTION {_S}.{name}();"
    )


def upgrade() -> None:
    op.execute(f"""CREATE TABLE {_CHANGES} (
        id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        asset_id UUID NOT NULL,
        book_id UUID NOT NULL,
        seq INTEGER NOT NULL,
        day DATE NOT NULL,
        difference NUMERIC(20, 6) NOT NULL,
        to_cost BOOLEAN NOT NULL,
        residual_percent NUMERIC(7, 4) NOT NULL,
        reference VARCHAR(200) NOT NULL,
        reason VARCHAR(500) NOT NULL,
        actor_id UUID,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_asset_cost_changes_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_asset_cost_changes_seq UNIQUE (tenant_id, asset_id, seq),
        CONSTRAINT fk_asset_cost_changes_asset FOREIGN KEY (tenant_id, asset_id)
            REFERENCES {_S}.assets (tenant_id, id) ON DELETE RESTRICT,
        CONSTRAINT fk_asset_cost_changes_tenant FOREIGN KEY (tenant_id)
            REFERENCES public.tenants (id) ON DELETE CASCADE
    )""")
    op.execute(f"ALTER TABLE {_CHANGES} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {_CHANGES} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY asset_cost_changes_tenant_isolation ON {_CHANGES} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(f"GRANT SELECT, INSERT ON {_CHANGES} TO app_user;")
    for table in (_VALUATIONS, _RUNS):
        op.execute(
            f"ALTER TABLE {table} ADD COLUMN booked_at TIMESTAMP WITH TIME ZONE, "
            "ADD COLUMN booked_by_id UUID"
        )
    op.execute(
        f"ALTER TABLE {_VALUATIONS} ADD COLUMN seq INTEGER, "
        "ADD COLUMN proof VARCHAR(200)"
    )
    op.execute(f"ALTER TABLE {_S}.asset_books ADD COLUMN cost_proof VARCHAR(200)")
    # the forced row policy binds the owner too: lifted for these statements,
    # in the same transaction, or nothing would be filled
    for table in (_VALUATIONS, _RUNS):
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"UPDATE {table} SET booked_at = updated_at "
            "WHERE status IN ('booked', 'reversed');"
        )
    # a later price used to rewrite booked assessments, giving all of one asset
    # the same new time: the asset's own event says when each was booked
    op.execute(f"ALTER TABLE {_EVENTS} NO FORCE ROW LEVEL SECURITY;")
    op.execute(f"""UPDATE {_VALUATIONS} AS v SET booked_at = e.occurred_at
        FROM {_EVENTS} AS e
        WHERE e.tenant_id = v.tenant_id AND e.asset_id = v.asset_id
            AND e.source_id = v.id AND e.event_type = 'asset_value_assessed'
            AND v.status IN ('booked', 'reversed');""")
    op.execute(f"ALTER TABLE {_EVENTS} FORCE ROW LEVEL SECURITY;")
    op.execute(f"""UPDATE {_VALUATIONS} AS v SET seq = n.seq FROM (
        SELECT id, row_number() OVER (
            PARTITION BY tenant_id, asset_id ORDER BY booked_at, id) AS seq
        FROM {_VALUATIONS} WHERE status IN ('booked', 'reversed')
    ) AS n WHERE v.id = n.id;""")
    for table in (_VALUATIONS, _RUNS):
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;")

    for table, states in _FROZEN:
        _trigger(
            f"{table}_keep_booked",
            table,
            "UPDATE OR DELETE",
            f"""IF OLD.status NOT IN ({states}) THEN
                RETURN COALESCE(NEW, OLD);
            END IF;
            IF TG_OP = 'UPDATE' AND OLD.status = 'booked'
               AND NEW.status = 'reversed'
               AND to_jsonb(NEW) - 'status' - 'updated_at'
                   = to_jsonb(OLD) - 'status' - 'updated_at' THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'booked value history is not changed';""",
        )
    _trigger(
        "write_off_lines_keep_booked",
        "write_off_lines",
        "INSERT OR UPDATE OR DELETE",
        f"""IF EXISTS (SELECT 1 FROM {_RUNS} r
                WHERE r.tenant_id = COALESCE(NEW.tenant_id, OLD.tenant_id)
                  AND r.id = COALESCE(NEW.run_id, OLD.run_id)
                  AND r.status <> 'draft') THEN
                RAISE EXCEPTION 'the lines of a booked run are not changed';
            END IF;
            RETURN COALESCE(NEW, OLD);""",
    )
    _trigger(
        "asset_cost_changes_added_only",
        "asset_cost_changes",
        "UPDATE OR DELETE",
        "RAISE EXCEPTION 'a later price is added, never changed';",
    )
    _trigger(
        "asset_books_keep_identity",
        "asset_books",
        "UPDATE OR DELETE",
        """IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'a book of an asset is not deleted';
            END IF;
            IF NEW.asset_id <> OLD.asset_id OR NEW.tenant_id <> OLD.tenant_id
               OR (OLD.start_on IS NOT NULL
                   AND NEW.currency_code <> OLD.currency_code) THEN
                RAISE EXCEPTION 'what a book is of does not change';
            END IF;
            RETURN NEW;""",
    )


def downgrade() -> None:
    for name, table in (
        *((f"{t}_keep_booked", t) for t, _ in _FROZEN),
        ("write_off_lines_keep_booked", "write_off_lines"),
        ("asset_books_keep_identity", "asset_books"),
    ):
        op.execute(f"DROP TRIGGER {name} ON {_S}.{table};")
        op.execute(f"DROP FUNCTION {_S}.{name}();")
    op.execute(f"ALTER TABLE {_VALUATIONS} DROP COLUMN seq, DROP COLUMN proof")
    op.execute(f"ALTER TABLE {_S}.asset_books DROP COLUMN cost_proof")
    for table in (_VALUATIONS, _RUNS):
        op.execute(
            f"ALTER TABLE {table} DROP COLUMN booked_at, DROP COLUMN booked_by_id"
        )
    op.execute(f"DROP TABLE {_CHANGES};")
    op.execute(f"DROP FUNCTION {_S}.asset_cost_changes_added_only();")
