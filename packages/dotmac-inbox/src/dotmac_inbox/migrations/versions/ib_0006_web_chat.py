"""Website chats: what one keeps beside its conversation, the names staff are
shown by, and conversations that can go to the recycle bin.

Revision ID: ib_0006_web_chat
Revises: ib_0005_replies_and_files
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.recycle_bin import (
    add_deletion_marks,
    add_follow_policy,
    declare_removal,
    remove_deletion_marks,
    remove_follow_policy,
    withdraw_removal,
)
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "ib_0006_web_chat"
down_revision = "ib_0005_replies_and_files"
branch_labels = None
REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "record_removal.v1",
)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_inbox"
#: What follows a conversation into the bin, in the order it is removed. A
#: message's files follow their message.
_CHILDREN = (
    ("conversation_read_states", "conversation_id"),
    ("later_replies", "conversation_id"),
    ("web_chats", "conversation_id"),
    ("messages", "conversation_id"),
)


def _table(name: str, *columns: Any) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        *columns,
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{name}_tenant",
        ),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{name}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user")


def _word(name: str, length: int) -> sa.Column[Any]:
    return sa.Column(name, sa.String(length), nullable=False, server_default="")


def _moment(name: str, *, nullable: bool = True) -> sa.Column[Any]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    _table(
        "web_chats",
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("key_digest", sa.String(64), nullable=False),
        _moment("key_used_at", nullable=False),
        _moment("seen_at", nullable=False),
        _word("said_name", 120),
        _word("said_address", 320),
        _word("page", 500),
        _word("confirmed_address", 320),
        _word("confirmed_form", 8),
        _word("code_digest", 64),
        _word("code_address", 320),
        _word("code_form", 8),
        _moment("code_until"),
        sa.Column("code_tries", sa.Integer(), nullable=False, server_default="0"),
        _moment("blocked_at"),
        _moment("mailed_through"),
        _word("rating_comment", 1000),
        sa.Column("code_wrong", sa.Integer(), nullable=False, server_default="0"),
        _word("team_shown", 160),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            [f"{_SCHEMA}.conversations.tenant_id", f"{_SCHEMA}.conversations.id"],
            name="fk_web_chats_conversation",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_web_chats_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "conversation_id", name="uq_web_chats_conversation"
        ),
        sa.UniqueConstraint("tenant_id", "key_digest", name="uq_web_chats_key"),
    )
    # no key to the conversation: the figures stay when the chat is removed
    _table(
        "chat_ratings",
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("week", sa.Date(), nullable=False),
        sa.Column("person_id", sa.Uuid(), nullable=True),
        _word("person_name", 200),
        _word("team_name", 160),
        sa.CheckConstraint("score >= 1", name="ck_chat_ratings_score"),
        sa.CheckConstraint("score <= 5", name="ck_chat_ratings_score_max"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_chat_ratings_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "conversation_id", name="uq_chat_ratings_conversation"
        ),
    )
    _table(
        "web_chat_names",
        sa.Column("party_id", sa.Uuid(), nullable=False),
        sa.Column("display_name", sa.String(60), nullable=False),
        sa.UniqueConstraint("tenant_id", "party_id", name="uq_web_chat_names_party"),
    )
    add_deletion_marks("conversations", schema=_SCHEMA)
    for table, column in _CHILDREN:
        add_follow_policy(table, schema=_SCHEMA, column=column, parent="conversations")
    declare_removal("conversations", schema=_SCHEMA, children=_CHILDREN)


def downgrade() -> None:
    withdraw_removal(schema=_SCHEMA, record_table="conversations")
    for table, column in _CHILDREN:
        remove_follow_policy(table, schema=_SCHEMA, column=column)
    remove_deletion_marks("conversations", schema=_SCHEMA)
    for name in ("web_chat_names", "chat_ratings", "web_chats"):
        op.drop_table(name, schema=_SCHEMA)
