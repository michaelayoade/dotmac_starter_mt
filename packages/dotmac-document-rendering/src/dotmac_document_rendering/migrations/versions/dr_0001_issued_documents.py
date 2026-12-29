"""Create the issued-document register.

Additive and add-only: the application login may insert a row and read it, never
change or remove one. A wrong document is corrected by issuing another.

Revision ID: dr_0001_issued_documents
Revises: (lineage root)
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "dr_0001_issued_documents"
down_revision = None
branch_labels = ("document_rendering",)
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.execute("CREATE SCHEMA IF NOT EXISTS mod_docrender;")
    op.execute("GRANT USAGE ON SCHEMA mod_docrender TO app_user, app_admin;")
    op.create_table(
        "issued_documents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("request_key", sa.String(200), nullable=False),
        sa.Column("record_type", sa.String(128), nullable=False),
        sa.Column("record_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.String(128), nullable=True),
        sa.Column("template_code", sa.String(128), nullable=False),
        sa.Column("template_version", sa.String(64), nullable=False),
        sa.Column("fingerprint", sa.String(71), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("pages", sa.Integer(), nullable=False),
        sa.Column("file_id", sa.Uuid(), nullable=False),
        sa.Column("omitted_assets", sa.JSON(), nullable=False),
        sa.Column("issued_by", sa.Uuid(), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_issued_documents_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_issued_documents_tenant_id"),
        sa.UniqueConstraint(
            "tenant_id", "request_key", name="uq_issued_documents_request"
        ),
        schema="mod_docrender",
    )
    op.create_index(
        "ix_issued_documents_record",
        "issued_documents",
        ["tenant_id", "record_type", "record_id"],
        schema="mod_docrender",
    )
    op.execute("ALTER TABLE mod_docrender.issued_documents ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_docrender.issued_documents FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY issued_documents_tenant_isolation
            ON mod_docrender.issued_documents
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute("REVOKE ALL ON mod_docrender.issued_documents FROM PUBLIC, app_user;")
    op.execute("GRANT SELECT, INSERT ON mod_docrender.issued_documents TO app_user;")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS mod_docrender.issued_documents;")
