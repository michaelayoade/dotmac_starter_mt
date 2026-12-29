# ruff: noqa: E501
"""`tk_0002_ticket_core` over a database that already holds a4 ticket rows."""

from __future__ import annotations

import uuid

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    active_permissions,
    install_permissions,
)
from dotmac_ticketing import service
from dotmac_ticketing.contracts import TicketActor, TicketEdit
from dotmac_ticketing.lifecycle import Status
from sqlalchemy import create_engine, text
from ticketing_support import (
    add_tenant,
    alembic_config,
    clear_new_data,
    core,
    scratch_database,
    tenant_session,
)

from alembic import command


def _columns(connection, table: str) -> dict[str, tuple[str, str | None]]:
    return {
        row[0]: (row[1], row[2])
        for row in connection.execute(
            text(
                "SELECT column_name, is_nullable, column_default FROM "
                "information_schema.columns WHERE table_schema = 'mod_tkt' "
                "AND table_name = :t"
            ),
            {"t": table},
        )
    }


ADDED = {
    "opened_by_id", "version", "author_kind", "author_email", "author_code", "requester_kind", "requester_email",
    "opener_kind", "contact_name", "contact_email", "contact_phone",
    "contact_address", "opened_at", "resolution_text",
    "category_id", "description_internal", "edited_at", "edited_by_id",
    "deleted_at", "deleted_by_id", "bin_entry_id", "close_count", "quiet", "priority_source", "team_source", "assignee_source",
}  # fmt: skip


def test_the_migration_only_adds_and_old_rows_keep_working() -> None:
    previous = active_permissions()
    install_permissions(PermissionCatalogue([]))
    try:
        _run()
    finally:
        install_permissions(previous)


def _run() -> None:
    with scratch_database("tkmig") as (_, admin_url, app_url):
        config = alembic_config(admin_url)
        command.upgrade(config, "tk_0001_tickets")
        admin = create_engine(admin_url)
        try:
            tenant = add_tenant(admin, "legacy")
            ticket, comment, platform, platform_comment = (
                uuid.uuid4() for _ in range(4)
            )
            before = {}
            with admin.begin() as connection:
                before = {
                    t: set(_columns(connection, t))
                    for t in (
                        "tickets",
                        "ticket_comments",
                        "platform_tickets",
                        "platform_ticket_comments",
                    )
                }
                assert "ticket_changes" not in {
                    r[0]
                    for r in connection.execute(
                        text(
                            "SELECT table_name FROM information_schema.tables "
                            "WHERE table_schema = 'mod_tkt'"
                        )
                    )
                }
                connection.execute(
                    text(
                        "INSERT INTO mod_tkt.tickets (id, tenant_id, number, title, "
                        "status, priority, requested_by_id) VALUES "
                        "(:i, :t, 'ERP-1', 'Imported', 'open', 'high', :r)"
                    ),
                    {"i": ticket, "t": tenant, "r": uuid.uuid4()},
                )
                connection.execute(
                    text(
                        "INSERT INTO mod_tkt.ticket_comments (id, tenant_id, ticket_id, "
                        "body, is_internal) VALUES (:i, :t, :k, 'old note', true)"
                    ),
                    {"i": comment, "t": tenant, "k": ticket},
                )
                connection.execute(
                    text(
                        "INSERT INTO mod_tkt.platform_tickets (id, number, title, status, "
                        "priority) VALUES (:i, 'CP-1', 'Vendor', 'new', 'low')"
                    ),
                    {"i": platform},
                )
                connection.execute(
                    text(
                        "INSERT INTO mod_tkt.platform_ticket_comments (id, ticket_id, body) "
                        "VALUES (:i, :k, 'vendor note')"
                    ),
                    {"i": platform_comment, "k": platform},
                )

            command.upgrade(config, "heads")

            with admin.begin() as connection:
                ticket_row = connection.execute(
                    text(
                        "SELECT version, opened_by_id, title, status, priority "
                        "FROM mod_tkt.tickets WHERE id = :i"
                    ),
                    {"i": ticket},
                ).one()
                assert tuple(ticket_row) == (1, None, "Imported", "open", "high")
                assert connection.execute(
                    text(
                        "SELECT author_kind, body, is_internal FROM "
                        "mod_tkt.ticket_comments WHERE id = :i"
                    ),
                    {"i": comment},
                ).one() == (None, "old note", True)  # unknown stays unknown
                assert connection.execute(
                    text(
                        "SELECT version, opened_by_id FROM mod_tkt.platform_tickets "
                        "WHERE id = :i"
                    ),
                    {"i": platform},
                ).one() == (1, None)
                assert (
                    connection.execute(
                        text(
                            "SELECT author_kind FROM mod_tkt.platform_ticket_comments "
                            "WHERE id = :i"
                        ),
                        {"i": platform_comment},
                    ).scalar()
                    is None
                )
                # Nothing from the first revision was removed or loosened.
                for table, old in before.items():
                    now = _columns(connection, table)
                    assert old <= set(now), table
                    assert set(now) - old <= ADDED
                tickets = _columns(connection, "tickets")
                assert tickets["opened_by_id"][0] == "YES"
                assert tickets["version"][0] == "NO"
                # Everything else that is new is optional, with no default.
                for name in ADDED - {
                    "version",
                    "description_internal",
                    "close_count",
                    "quiet",
                    "priority_source",
                    "team_source",
                    "assignee_source",
                }:
                    if name in tickets:
                        assert tickets[name][0] == "YES", name
                assert _columns(connection, "ticket_comments")["author_kind"] == (
                    "YES",
                    None,
                )
                indexes = {
                    r[0]
                    for r in connection.execute(
                        text(
                            "SELECT indexname FROM pg_indexes WHERE schemaname = 'mod_tkt'"
                        )
                    )
                }
                assert {
                    "ix_tickets_tenant_created",
                    "ix_tickets_tenant_updated",
                    "ix_ticket_changes_tenant_ticket",
                    "ix_platform_ticket_changes_ticket",
                } <= indexes

            # The service works on the old row, and writes history for it.
            app = create_engine(app_url)
            try:
                scope = TenantScope(tenant)
                actor = TicketActor("staff", uuid.uuid4())
                with tenant_session(app, tenant) as db:
                    moved = core.transition_ticket(
                        db,
                        scope=scope,
                        actor=actor,
                        ticket_id=ticket,
                        expected_version=1,
                        target=Status.RESOLVED,
                    )
                    first_version = moved.version
                    edited = core.update_ticket(
                        db,
                        scope=scope,
                        actor=actor,
                        ticket_id=ticket,
                        expected_version=2,
                        changes=TicketEdit(title="Imported, fixed"),
                    )
                    added = core.add_comment(
                        db,
                        scope=scope,
                        actor=actor,
                        ticket_id=ticket,
                        body="reply",
                        is_internal=False,
                        key="m-1",
                    )
                    public = service.list_comments(
                        db, scope=scope, ticket_id=ticket, include_internal=False
                    )
                    lines = service.list_ticket_changes(
                        db, scope=scope, ticket_id=ticket
                    )
                    assert (first_version, edited.version) == (2, 3)
                    assert [c.body for c in public] == [
                        "reply"
                    ]  # old note stays internal
                    assert added.comment.author_kind == "staff"
                    assert [(c.field, c.old_value, c.new_value) for c in lines] == [
                        ("status", "open", "resolved"),
                        ("title", "Imported", "Imported, fixed"),
                    ]
                    db.commit()
            finally:
                app.dispose()

            # And it goes back: the first revision's columns and rows survive.
            with admin.begin() as connection:
                clear_new_data(connection)
            command.downgrade(config, "tk_0001_tickets")
            with admin.begin() as connection:
                for table, old in before.items():
                    assert set(_columns(connection, table)) == old, table
                assert (
                    connection.execute(
                        text("SELECT title FROM mod_tkt.tickets WHERE id = :i"),
                        {"i": ticket},
                    ).scalar()
                    == "Imported, fixed"
                )
        finally:
            admin.dispose()
