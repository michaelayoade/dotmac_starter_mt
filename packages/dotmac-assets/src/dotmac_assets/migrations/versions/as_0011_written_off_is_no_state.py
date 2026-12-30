""" "Fully written off" leaves the states of an asset: it is worked out from the book.

Revision ID: as_0011_no_written_off_state
Revises: as_0010_handouts
"""

from __future__ import annotations

from alembic import op

revision = "as_0011_no_written_off_state"
down_revision = "as_0010_handouts"
branch_labels = None
depends_on = None

_ASSETS = "mod_assets.assets"
_STATES = (
    "'registered', 'in_service', 'in_store', 'faulty', 'under_repair', "
    "{}'out_of_service', 'retired', 'disposed'"
)
#: Where a state from before is kept and may be put back.
_KEPT = (("assets", "state"), ("asset_disposals", "prior_state"))


def upgrade() -> None:
    # the forced row policy binds the owner too: lifted for these statements,
    # in the same transaction, or nothing would be moved
    for table, column in _KEPT:
        op.execute(f"ALTER TABLE mod_assets.{table} NO FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"UPDATE mod_assets.{table} SET {column} = 'in_service' "
            f"WHERE {column} = 'fully_written_off';"
        )
        op.execute(f"ALTER TABLE mod_assets.{table} FORCE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {_ASSETS} DROP CONSTRAINT ck_assets_state;")
    op.execute(
        f"ALTER TABLE {_ASSETS} ADD CONSTRAINT ck_assets_state "
        f"CHECK (state IN ({_STATES.format('')}));"
    )


def downgrade() -> None:
    op.execute(f"ALTER TABLE {_ASSETS} DROP CONSTRAINT ck_assets_state;")
    op.execute(
        f"ALTER TABLE {_ASSETS} ADD CONSTRAINT ck_assets_state "
        f"CHECK (state IN ({_STATES.format("'fully_written_off', ")}));"
    )
