"""Whether a daily total counts, and which entry is its own (MF01).

Revision ID: ac_0032_total_counts
Revises: ac_0031_check_moved
Create Date: 2026-12-28

A receipt keeps a person's word whether its total counts (empty: as the sender
says), with who, when and why, and the n of its own entry "book:n" (empty on
what is here: its identity tells). At most one "book" entry of a document
stands.

It stops, with nothing changed and with the first ten numbers named, where a
document already has two such entries, where an entry made by "Post the
difference" stands (what it posted can't be read total by total), and where a
receipt holds a word of the buttons before these (`settled_how`): one word stood
for opposite histories, so none is turned into yes or no. Neither those buttons
nor their words ever left a build.

A word needs who gave it, when and why. `settled_how` is written by nothing any
more, so the application may no longer change it.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.row_security import require_every_organisation

from alembic import op

revision = "ac_0032_total_counts"
down_revision = "ac_0031_check_moved"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"
_TOTALS = "received_totals"
_MAY_CHANGE = "counts, counts_by, counts_at, counts_why, entry_n"
#: One entry that stands of a document booked through the ledger. As it was
#: before, "book:1" was the only one, so no row breaks it.
_ONE_BOOKED = "uq_journal_entries_one_booked"

_SAID = "ck_received_totals_word_said"
_WHO_AND_WHY = (
    "counts IS NULL OR (counts_by <> '' AND counts_at IS NOT NULL AND counts_why <> '')"
)

#: Each refuses with how many rows it found and the first ten of them.
_STOPS = """
DO $$
DECLARE
    found bigint;
    names text;
BEGIN
    SELECT count(*), string_agg(said, ', ' ORDER BY said) FILTER (WHERE nth <= 10)
    INTO found, names
    FROM (
        SELECT number AS said, row_number() OVER (ORDER BY number) AS nth
        FROM mod_accounting.journal_entries
        WHERE status = 'POSTED' AND source_version LIKE 'book:%'
        AND (tenant_id, source_owner, source_document_kind, source_document_id) IN (
            SELECT tenant_id, source_owner, source_document_kind, source_document_id
            FROM mod_accounting.journal_entries
            WHERE status = 'POSTED' AND source_version LIKE 'book:%'
            GROUP BY tenant_id, source_owner, source_document_kind, source_document_id
            HAVING count(*) > 1
        )
    ) AS twice;
    IF found > 0 THEN
        RAISE EXCEPTION USING MESSAGE = found || ' posted book entries share their '
            'document with another one: ' || names || '. A person has to reverse all '
            'but one of each document before this upgrade. Nothing was changed.';
    END IF;

    SELECT count(*), string_agg(said, ', ' ORDER BY said) FILTER (WHERE nth <= 10)
    INTO found, names
    FROM (
        SELECT number AS said, row_number() OVER (ORDER BY number) AS nth
        FROM mod_accounting.journal_entries
        WHERE status = 'POSTED' AND source_owner = 'accounting'
        AND source_document_kind = 'total_difference'
    ) AS typed;
    IF found > 0 THEN
        RAISE EXCEPTION USING MESSAGE = found || ' posted entries of "Post the '
            'difference" stand: ' || names || '. Reverse them with the version that '
            'made them, then upgrade. Nothing was changed.';
    END IF;

    SELECT count(*), string_agg(said, ', ' ORDER BY nth) FILTER (WHERE nth <= 10)
    INTO found, names
    FROM (
        SELECT currency || ' ' || number || ' of ' || coalesce(day::text, '-') AS said,
            row_number() OVER (ORDER BY currency, number, id) AS nth
        FROM mod_accounting.received_totals
        WHERE settled_how <> ''
    ) AS worded;
    IF found > 0 THEN
        RAISE EXCEPTION USING MESSAGE = found || ' daily totals hold a word of the '
            'buttons before this version: ' || names || '. Take the word back with '
            'the version that wrote it, then upgrade and answer "Does it count?". '
            'Nothing was changed.';
    END IF;
END $$
"""


def upgrade() -> None:
    # a login that row security filters would see none and say nothing
    require_every_organisation(revision)
    op.execute(_STOPS)
    for column in (
        sa.Column("counts", sa.Boolean(), nullable=True),
        sa.Column("counts_by", sa.String(255), nullable=False, server_default=""),
        sa.Column("counts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("counts_why", sa.String(500), nullable=False, server_default=""),
        sa.Column("entry_n", sa.Integer(), nullable=True),
    ):
        op.add_column(_TOTALS, column, schema=_SCHEMA)
    op.create_index(
        _ONE_BOOKED,
        "journal_entries",
        ["tenant_id", "source_owner", "source_document_kind", "source_document_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status = 'POSTED' AND source_version LIKE 'book:%'"),
    )
    op.create_check_constraint(_SAID, _TOTALS, _WHO_AND_WHY, schema=_SCHEMA)
    table = f"{_SCHEMA}.{_TOTALS}"
    op.execute(f"GRANT UPDATE ({_MAY_CHANGE}) ON {table} TO app_user")
    op.execute(f"REVOKE UPDATE (settled_how) ON {table} FROM app_user")


def downgrade() -> None:
    table = f"{_SCHEMA}.{_TOTALS}"
    op.execute(f"GRANT UPDATE (settled_how) ON {table} TO app_user")
    op.execute(f"REVOKE UPDATE ({_MAY_CHANGE}) ON {table} FROM app_user")
    op.drop_constraint(_SAID, _TOTALS, schema=_SCHEMA, type_="check")
    op.drop_index(_ONE_BOOKED, "journal_entries", schema=_SCHEMA)
    for name in ("entry_n", "counts_why", "counts_at", "counts_by", "counts"):
        op.drop_column(_TOTALS, name, schema=_SCHEMA)
