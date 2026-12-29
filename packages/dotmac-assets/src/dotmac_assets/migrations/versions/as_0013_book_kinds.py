"""Further kinds of valuation book beside the ledger's.

Revision ID: as_0013_book_kinds
Revises: as_0012_value_history

Every book there is keeps an empty kind: it is the ledger's.
"""

from __future__ import annotations

from alembic import op

revision = "as_0013_book_kinds"
down_revision = "as_0012_value_history"
branch_labels = None
depends_on = None

_S = "mod_assets"
_NEW = ("asset_book_kinds", "asset_book_terms", "asset_disposal_books")
_WITH_KIND = ("asset_books", "asset_valuations", "write_off_runs")
_OPEN = "status IN ('draft', 'booked')"


def _standard(table: str) -> str:
    return f"""id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT fk_{table}_tenant FOREIGN KEY (tenant_id)
            REFERENCES public.tenants (id) ON DELETE CASCADE"""


def _of(table: str, column: str, target: str, name: str) -> str:
    return (
        f"CONSTRAINT {name} FOREIGN KEY (tenant_id, {column}) "
        f"REFERENCES {_S}.{target} (tenant_id, id) ON DELETE RESTRICT"
    )


def _keep_identity(with_kind: str) -> None:
    op.execute(f"""CREATE OR REPLACE FUNCTION {_S}.asset_books_keep_identity()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'a book of an asset is not deleted';
            END IF;
            IF NEW.asset_id <> OLD.asset_id OR NEW.tenant_id <> OLD.tenant_id
               {with_kind}
               OR (OLD.start_on IS NOT NULL
                   AND NEW.currency_code <> OLD.currency_code) THEN
                RAISE EXCEPTION 'what a book is of does not change';
            END IF;
            RETURN NEW;
        END $$;""")


def upgrade() -> None:
    op.execute(f"""CREATE TABLE {_S}.asset_book_kinds (
        {_standard("asset_book_kinds")},
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        code VARCHAR(40) NOT NULL,
        name VARCHAR(200) NOT NULL,
        assessed BOOLEAN DEFAULT true NOT NULL,
        active BOOLEAN DEFAULT true NOT NULL,
        CONSTRAINT uq_asset_book_kinds_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_asset_book_kinds_code UNIQUE (tenant_id, code)
    )""")
    op.execute(f"""CREATE TABLE {_S}.asset_book_terms (
        {_standard("asset_book_terms")},
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        book_kind_id UUID NOT NULL,
        category_id UUID NOT NULL,
        method VARCHAR(17) DEFAULT 'straight_line' NOT NULL,
        months INTEGER NOT NULL,
        residual_percent NUMERIC(9, 4) NOT NULL,
        CONSTRAINT uq_asset_book_terms_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_asset_book_terms UNIQUE (tenant_id, book_kind_id, category_id),
        {_of("asset_book_terms", "book_kind_id", "asset_book_kinds",
             "fk_asset_book_terms_kind")},
        {_of("asset_book_terms", "category_id", "asset_categories",
             "fk_asset_book_terms_category")},
        CONSTRAINT ck_asset_book_terms_method CHECK (method IN
            ('straight_line', 'declining_balance', 'double_declining')),
        CONSTRAINT ck_asset_book_terms_months CHECK (months >= 1),
        CONSTRAINT ck_asset_book_terms_residual_percent
            CHECK (residual_percent >= 0 AND residual_percent <= 100)
    )""")
    op.execute(f"""CREATE TABLE {_S}.asset_disposal_books (
        {_standard("asset_disposal_books")},
        disposal_id UUID NOT NULL,
        book_kind_id UUID NOT NULL,
        cost NUMERIC(20, 6) NOT NULL,
        written_off NUMERIC(20, 6) NOT NULL,
        value NUMERIC(20, 6) NOT NULL,
        gain_or_loss NUMERIC(20, 6) NOT NULL,
        CONSTRAINT uq_asset_disposal_books_id UNIQUE (tenant_id, id),
        CONSTRAINT uq_asset_disposal_books_book
            UNIQUE (tenant_id, disposal_id, book_kind_id),
        {_of("asset_disposal_books", "disposal_id", "asset_disposals",
             "fk_asset_disposal_books_disposal")},
        {_of("asset_disposal_books", "book_kind_id", "asset_book_kinds",
             "fk_asset_disposal_books_kind")}
    )""")
    for name in _NEW:
        table = f"{_S}.{name}"
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"CREATE POLICY {name}_tenant_isolation ON {table} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id());"
        )
    for name in ("asset_book_kinds", "asset_book_terms"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_S}.{name} TO app_user;")
    op.execute(f"GRANT SELECT, INSERT ON {_S}.asset_disposal_books TO app_user;")
    op.execute(f"""CREATE FUNCTION {_S}.asset_disposal_books_added_only()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'what a disposal found is not changed';
        END $$;""")
    op.execute(
        "CREATE TRIGGER asset_disposal_books_added_only BEFORE UPDATE OR DELETE "
        f"ON {_S}.asset_disposal_books FOR EACH ROW "
        f"EXECUTE FUNCTION {_S}.asset_disposal_books_added_only();"
    )

    for table in _WITH_KIND:
        op.execute(f"ALTER TABLE {_S}.{table} ADD COLUMN book_kind_id UUID")
        op.execute(
            f"ALTER TABLE {_S}.{table} ADD CONSTRAINT fk_{table}_kind "
            f"FOREIGN KEY (tenant_id, book_kind_id) REFERENCES "
            f"{_S}.asset_book_kinds (tenant_id, id) ON DELETE RESTRICT"
        )
    # one book of the ledger per asset, and one of each further kind
    op.execute(f"ALTER TABLE {_S}.asset_books DROP CONSTRAINT uq_asset_books_asset")
    op.execute(
        f"CREATE UNIQUE INDEX uq_asset_books_asset ON {_S}.asset_books "
        "(tenant_id, asset_id) WHERE book_kind_id IS NULL"
    )
    op.execute(
        f"ALTER TABLE {_S}.asset_books ADD CONSTRAINT uq_asset_books_asset_kind "
        "UNIQUE (tenant_id, asset_id, book_kind_id)"
    )
    op.execute(f"DROP INDEX {_S}.uq_write_off_runs_month")
    op.execute(
        f"CREATE UNIQUE INDEX uq_write_off_runs_month ON {_S}.write_off_runs "
        f"(tenant_id, month, currency_code) WHERE {_OPEN} AND book_kind_id IS NULL"
    )
    op.execute(
        f"CREATE UNIQUE INDEX uq_write_off_runs_kind_month ON {_S}.write_off_runs "
        f"(tenant_id, month, currency_code, book_kind_id) WHERE {_OPEN}"
    )
    _keep_identity("OR NEW.book_kind_id IS DISTINCT FROM OLD.book_kind_id")


def downgrade() -> None:
    # Refuses where a further book exists: its rows can't become the ledger's.
    for table in _WITH_KIND:
        op.execute(f"ALTER TABLE {_S}.{table} NO FORCE ROW LEVEL SECURITY;")
        op.execute(f"""DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM {_S}.{table} WHERE book_kind_id IS NOT NULL)
            THEN RAISE EXCEPTION 'further books exist; not taken back';
            END IF;
        END $$;""")
        op.execute(f"ALTER TABLE {_S}.{table} FORCE ROW LEVEL SECURITY;")
    _keep_identity("")
    op.execute(f"DROP INDEX {_S}.uq_write_off_runs_kind_month")
    op.execute(f"DROP INDEX {_S}.uq_write_off_runs_month")
    op.execute(
        f"CREATE UNIQUE INDEX uq_write_off_runs_month ON {_S}.write_off_runs "
        f"(tenant_id, month, currency_code) WHERE {_OPEN}"
    )
    op.execute(
        f"ALTER TABLE {_S}.asset_books DROP CONSTRAINT uq_asset_books_asset_kind"
    )
    op.execute(f"DROP INDEX {_S}.uq_asset_books_asset")
    op.execute(
        f"ALTER TABLE {_S}.asset_books ADD CONSTRAINT uq_asset_books_asset "
        "UNIQUE (tenant_id, asset_id)"
    )
    for table in _WITH_KIND:
        op.execute(f"ALTER TABLE {_S}.{table} DROP COLUMN book_kind_id")
    op.execute(f"DROP TABLE {_S}.asset_disposal_books;")
    op.execute(f"DROP FUNCTION {_S}.asset_disposal_books_added_only();")
    op.execute(f"DROP TABLE {_S}.asset_book_terms;")
    op.execute(f"DROP TABLE {_S}.asset_book_kinds;")
