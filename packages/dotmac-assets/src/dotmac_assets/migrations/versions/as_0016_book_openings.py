"""A further book opened on an asset already in use.

Revision ID: as_0016_book_openings
Revises: as_0015_disposal_catches_up
"""

from __future__ import annotations

from alembic import op

revision = "as_0016_book_openings"
down_revision = "as_0015_disposal_catches_up"
branch_labels = None
depends_on = None

_S = "mod_assets"
_T = f"{_S}.asset_book_openings"


def upgrade() -> None:
    op.execute(f"""CREATE TABLE {_T} (
        id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        asset_id UUID NOT NULL,
        book_kind_id UUID NOT NULL,
        opened_on DATE NOT NULL,
        cost NUMERIC(20, 6) NOT NULL,
        written_off NUMERIC(20, 6) NOT NULL,
        months_taken INTEGER NOT NULL,
        currency_code VARCHAR(3) NOT NULL,
        basis VARCHAR(500) NOT NULL,
        status VARCHAR(9) DEFAULT 'draft' NOT NULL,
        created_by_id UUID NOT NULL,
        confirmed_at TIMESTAMP WITH TIME ZONE,
        confirmed_by_id UUID,
        proof VARCHAR(200),
        PRIMARY KEY (id),
        CONSTRAINT fk_asset_book_openings_tenant FOREIGN KEY (tenant_id)
            REFERENCES public.tenants (id) ON DELETE CASCADE,
        CONSTRAINT uq_asset_book_openings_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT fk_asset_book_openings_asset FOREIGN KEY (tenant_id, asset_id)
            REFERENCES {_S}.assets (tenant_id, id) ON DELETE RESTRICT,
        CONSTRAINT fk_asset_book_openings_kind FOREIGN KEY (tenant_id, book_kind_id)
            REFERENCES {_S}.asset_book_kinds (tenant_id, id) ON DELETE RESTRICT,
        CONSTRAINT ck_asset_book_openings_status CHECK (status IN
            ('draft', 'confirmed', 'cancelled', 'reversed')),
        CONSTRAINT ck_asset_book_openings_values CHECK (written_off >= 0
            AND written_off <= cost AND months_taken >= 0)
    )""")
    op.execute(
        f"CREATE UNIQUE INDEX uq_asset_book_openings_confirmed ON {_T} "
        "(tenant_id, asset_id, book_kind_id) WHERE status = 'confirmed'"
    )
    op.execute(f"ALTER TABLE {_T} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {_T} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY asset_book_openings_tenant_isolation ON {_T} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {_T} TO app_user;")
    op.execute(f"""CREATE FUNCTION {_S}.asset_book_openings_keep()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.status = 'draft' AND TG_OP = 'UPDATE' THEN
                RETURN NEW;
            END IF;
            IF TG_OP = 'UPDATE' AND OLD.status = 'confirmed'
               AND NEW.status = 'reversed'
               AND to_jsonb(NEW) - 'status' - 'updated_at'
                   = to_jsonb(OLD) - 'status' - 'updated_at' THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'a book opening is not changed';
        END $$;""")
    op.execute(
        f"CREATE TRIGGER asset_book_openings_keep BEFORE UPDATE OR DELETE ON {_T} "
        f"FOR EACH ROW EXECUTE FUNCTION {_S}.asset_book_openings_keep();"
    )


def downgrade() -> None:
    op.execute(f"DROP TABLE {_T};")
    op.execute(f"DROP FUNCTION {_S}.asset_book_openings_keep();")
