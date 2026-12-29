"""Kinds of book written off by the year, and a book's lower cost.

Revision ID: as_0018_yearly_method
Revises: as_0018_term_retired

Every kind and book there is stays written off by the month; no amount changes.
"""

from __future__ import annotations

from alembic import op

revision = "as_0018_yearly_method"
down_revision = "as_0018_term_retired"
branch_labels = None
depends_on = None

_S = "mod_assets"
_KINDS = f"{_S}.asset_book_kinds"
_TERMS = f"{_S}.asset_book_terms"
_BOOKS = f"{_S}.asset_books"
_LINES = f"{_S}.write_off_lines"

_MONTHLY_BOOKS = "months > 0 AND months_taken >= 0 AND months_taken <= months"
_EITHER_BOOKS = (
    "months_taken >= 0 AND ((yearly IS NULL AND months IS NOT NULL "
    "AND months > 0 AND months_taken <= months) OR "
    "(yearly IS NOT NULL AND months IS NULL AND book_kind_id IS NOT NULL))"
)


def upgrade() -> None:
    op.execute(f"""ALTER TABLE {_KINDS}
        ADD COLUMN period VARCHAR(5) DEFAULT 'month' NOT NULL,
        ADD COLUMN year_start_month INTEGER,
        ADD COLUMN confirmed_by VARCHAR(200),
        ADD COLUMN confirmed_on DATE,
        ADD CONSTRAINT ck_asset_book_kinds_period CHECK (period IN ('month', 'year')),
        ADD CONSTRAINT ck_asset_book_kinds_year_start_month
            CHECK (year_start_month >= 1 AND year_start_month <= 12)""")
    op.execute(f"""ALTER TABLE {_TERMS}
        ALTER COLUMN months DROP NOT NULL,
        ALTER COLUMN residual_percent DROP NOT NULL,
        ADD COLUMN first_percent NUMERIC(9, 4),
        ADD COLUMN yearly_percent NUMERIC(9, 4),
        ADD COLUMN yearly_of VARCHAR(15) DEFAULT 'cost' NOT NULL,
        ADD COLUMN first_year_yearly BOOLEAN DEFAULT true NOT NULL,
        ADD COLUMN first_year_by_months BOOLEAN DEFAULT false NOT NULL,
        ADD COLUMN disposal_year BOOLEAN DEFAULT false NOT NULL,
        ADD COLUMN stays_amount NUMERIC(20, 6),
        ADD COLUMN stays_currency VARCHAR(3),
        ADD CONSTRAINT ck_asset_book_terms_first_percent
            CHECK (first_percent >= 0 AND first_percent <= 100),
        ADD CONSTRAINT ck_asset_book_terms_yearly_percent
            CHECK (yearly_percent >= 0 AND yearly_percent <= 100),
        ADD CONSTRAINT ck_asset_book_terms_yearly_of
            CHECK (yearly_of IN ('cost', 'cost_less_first', 'left')),
        ADD CONSTRAINT ck_asset_book_terms_stays_currency
            CHECK (stays_currency ~ '^[A-Z]{{3}}$')""")
    op.execute(f"""ALTER TABLE {_BOOKS}
        ALTER COLUMN months DROP NOT NULL,
        ADD COLUMN yearly JSON,
        ADD COLUMN lower_reason VARCHAR(500)""")
    op.execute(f"ALTER TABLE {_BOOKS} DROP CONSTRAINT ck_asset_books_months")
    op.execute(
        f"ALTER TABLE {_BOOKS} ADD CONSTRAINT ck_asset_books_months "
        f"CHECK ({_EITHER_BOOKS})"
    )
    op.execute(f"ALTER TABLE {_LINES} ADD COLUMN value_after NUMERIC(20, 6)")


def downgrade() -> None:
    op.execute(f"ALTER TABLE {_LINES} DROP COLUMN value_after")
    op.execute(f"ALTER TABLE {_BOOKS} DROP CONSTRAINT ck_asset_books_months")
    # fails where a yearly book exists: it can't become a monthly one
    op.execute(f"ALTER TABLE {_BOOKS} ALTER COLUMN months SET NOT NULL")
    op.execute(
        f"ALTER TABLE {_BOOKS} ADD CONSTRAINT ck_asset_books_months "
        f"CHECK ({_MONTHLY_BOOKS})"
    )
    op.execute(f"ALTER TABLE {_BOOKS} DROP COLUMN yearly, DROP COLUMN lower_reason")
    op.execute(f"""ALTER TABLE {_TERMS}
        ALTER COLUMN months SET NOT NULL,
        ALTER COLUMN residual_percent SET NOT NULL,
        DROP COLUMN first_percent, DROP COLUMN yearly_percent,
        DROP COLUMN yearly_of, DROP COLUMN first_year_yearly,
        DROP COLUMN first_year_by_months, DROP COLUMN disposal_year,
        DROP COLUMN stays_amount, DROP COLUMN stays_currency""")
    op.execute(f"""ALTER TABLE {_KINDS}
        DROP COLUMN period, DROP COLUMN year_start_month,
        DROP COLUMN confirmed_by, DROP COLUMN confirmed_on""")
