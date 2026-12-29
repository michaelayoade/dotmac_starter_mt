"""Who may read a legal page without signing in; a mark of the text put to a
customer.

Revision ID: cu_0013_legal_public
Revises: cu_0012_offline
"""

import sqlalchemy as sa

from alembic import op

revision = "cu_0013_legal_public"
down_revision = "cu_0012_offline"
branch_labels = None
depends_on = None

_SCHEMA = "mod_customers"


def upgrade() -> None:
    op.add_column(
        "customer_legal_versions",
        sa.Column(
            "anyone_reads", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema=_SCHEMA,
    )
    # What anyone could read before the tick stays readable: a privacy notice
    # never disappears by an upgrade. The forced row policy binds the owner too,
    # who has no tenant here: lifted for this one statement, in this transaction.
    op.execute(
        "ALTER TABLE mod_customers.customer_legal_versions NO FORCE ROW LEVEL SECURITY"
    )
    op.execute(
        "UPDATE mod_customers.customer_legal_versions SET anyone_reads = true "
        "WHERE status = 'published'"
    )
    op.execute(
        "ALTER TABLE mod_customers.customer_legal_versions FORCE ROW LEVEL SECURITY"
    )
    op.add_column(
        "customer_legal_acceptances",
        sa.Column("wording_mark", sa.String(64)),
        schema=_SCHEMA,
    )
    # A published text is the proof of what was agreed to: never rewritten or
    # deleted, whoever asks. The organisation going altogether still takes it.
    op.execute(
        "CREATE FUNCTION mod_customers.legal_version_stays() RETURNS trigger "
        "LANGUAGE plpgsql SET search_path = pg_catalog AS $$ BEGIN "
        "IF TG_OP = 'DELETE' THEN "
        "IF OLD.status <> 'draft' AND EXISTS "
        "(SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id) THEN "
        "RAISE EXCEPTION 'a published legal text is never deleted'; END IF; "
        "RETURN OLD; END IF; "
        "IF OLD.status <> 'draft' AND (NEW.status = 'draft' OR "
        "(NEW.page, NEW.title, NEW.body, NEW.effective_from) IS DISTINCT FROM "
        "(OLD.page, OLD.title, OLD.body, OLD.effective_from)) THEN "
        "RAISE EXCEPTION 'a published legal text is never changed'; END IF; "
        "RETURN NEW; END $$"
    )
    op.execute(
        "CREATE TRIGGER legal_version_stays BEFORE UPDATE OR DELETE "
        "ON mod_customers.customer_legal_versions "
        "FOR EACH ROW EXECUTE FUNCTION mod_customers.legal_version_stays()"
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER legal_version_stays ON mod_customers.customer_legal_versions"
    )
    op.execute("DROP FUNCTION mod_customers.legal_version_stays()")
    op.drop_column("customer_legal_acceptances", "wording_mark", schema=_SCHEMA)
    op.drop_column("customer_legal_versions", "anyone_reads", schema=_SCHEMA)
