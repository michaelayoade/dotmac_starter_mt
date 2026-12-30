"""The filing layer nothing reached is removed: classification, evidence packs,
submissions and acknowledgements. Refused while any of it is kept.

Revision ID: cr_0005_filing_layer_gone
Revises: cr_0004_duty_file
"""

from __future__ import annotations

from alembic import op

revision = "cr_0005_filing_layer_gone"
down_revision = "cr_0004_duty_file"
branch_labels = None
depends_on = None

S = "mod_compliance"
#: In the order they can be dropped: each before what it points at.
TABLES = (
    "regulator_acknowledgements",
    "filing_submissions",
    "evidence_sections",
    "evidence_packs",
    "classification_revisions",
)


def upgrade() -> None:
    # Forced row security would hide the rows from the count.
    for table in TABLES:
        op.execute(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
    held = " OR ".join(f"EXISTS (SELECT 1 FROM {S}.{table})" for table in TABLES)
    op.execute(f"""DO $$ BEGIN
        IF {held} THEN
            RAISE EXCEPTION 'filing evidence is still kept; nothing was removed';
        END IF;
    END $$""")
    for table in TABLES:
        op.execute(f"DROP TABLE {S}.{table}")


def downgrade() -> None:
    raise RuntimeError("removed tables do not come back; restore the backup")
