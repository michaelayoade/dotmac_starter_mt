"""The second road to a report is removed: report definitions, profiles, runs,
classification and filing. Refused while any of it is kept.

Revision ID: rp_0016_filed_layer_gone
Revises: rp_0015_kept_copies
"""

from __future__ import annotations

from alembic import op

revision = "rp_0016_filed_layer_gone"
down_revision = "rp_0015_kept_copies"
branch_labels = None
depends_on = None

S = "mod_reporting"
TABLES = (
    "reports",
    "report_recipients",
    "report_profiles",
    "report_mappings",
    "report_runs",
    "report_rows",
    "classify_categories",
    "classify_words",
    "classify_reviews",
    "classify_row_classes",
    "filing_settings",
    "filing_corrections",
    "filing_runs",
    "filing_sections",
    "filing_acknowledgements",
    "period_claims",
    "period_claim_events",
)
FUNCTIONS = (
    "rp_refuse_published_profile()",
    "rp_refuse_published_child()",
    "rp_refuse_final_rows()",
    "rp_guard_rows()",
    "rp_guard_run()",
    "rp_retention_passed(uuid)",
    "rp_review_append_only()",
    "rp_filing_guard()",
    "rp_refuse_change()",
    "rp_claim_history_guard()",
)


def upgrade() -> None:
    # Forced row security would hide the rows from the count.
    for table in TABLES:
        op.execute(f"ALTER TABLE {S}.{table} NO FORCE ROW LEVEL SECURITY")
    held = " OR ".join(f"EXISTS (SELECT 1 FROM {S}.{table})" for table in TABLES)
    op.execute(f"""DO $$ BEGIN
        IF {held} THEN
            RAISE EXCEPTION 'filed reports are still kept; nothing was removed';
        END IF;
    END $$""")
    op.execute("DROP TABLE " + ", ".join(f"{S}.{table}" for table in TABLES))
    for function in FUNCTIONS:
        op.execute(f"DROP FUNCTION IF EXISTS {S}.{function}")


def downgrade() -> None:
    raise RuntimeError("removed tables do not come back; restore the backup")
