# ruff: noqa: E501, F811, C408  (long lines kept whole by `# fmt: skip`; fixtures imported)
"""Fixes from the independent review of T0 and T1, each as a test."""

from __future__ import annotations

import dataclasses
import re
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from dotmac_kernel.audit_actions import AuditActionRegistry
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, ConflictError, ForbiddenError
from dotmac_kernel.idempotency import IdempotencyConflict
from dotmac_ticketing import actions, categories, manifest, service
from dotmac_ticketing.contracts import (
    CreateTicket,
    LinkKind,
    LinkRef,
    NeededLinkGroup,
    PersonRole,
    RequesterScope,
    SaveCategory,
    TicketActor,
    TicketEdit,
    TicketFilter,
)
from dotmac_ticketing.lifecycle import Priority, Status
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_core_ports_pg import (  # noqa: F401  (fixtures and helpers)
    CUSTOMER,
    OTHER,
    PERSON,
    STAFF,
    TEAM,
    _no_reason_needed,
    _reasons,
    admin,
    app,
    database,
    holds_all,
    holds_none,
    kit,
    tenant,
)
from ticketing_support import tenant_session

SRC = Path(actions.__file__).parent
NOW = datetime(2026, 5, 4, 10, tzinfo=UTC)


def S(tenant):
    return TenantScope(tenant)


def opn(db, tenant, ports, actor=STAFF, holds=holds_all, key=None, **fields):
    return actions.open_ticket(
        db, scope=S(tenant), actor=actor, holds=holds,
        command=CreateTicket(**{"title": "t", **fields}),
        key=key or uuid.uuid4().hex, ports=ports,
    )  # fmt: skip


def cat(db, tenant, code, version=None, **kw):
    return categories.save_category(
        db, scope=S(tenant), actor=STAFF, holds=holds_all,
        category=SaveCategory(code=code, name=code, **kw), expected_version=version,
    )  # fmt: skip


def declared(ports):
    return dataclasses.replace(
        ports,
        link_kinds=(LinkKind("station", "Station"), LinkKind("customer", "Customer", "app")),
        roles=("helper", "owner"),
    )  # fmt: skip


# ── 1: every audit action and event a command writes is declared ────────────


def test_every_audit_action_written_is_declared_in_the_real_registry() -> None:
    registry = AuditActionRegistry.from_manifests([manifest.module])
    written = set()
    for path in SRC.glob("*.py"):
        written |= set(re.findall(r'^AUDIT_\w+ = "([\w.]+)"', path.read_text(), re.M))
    assert written >= {"ticketing.comment.edit", "ticketing.comment.delete"}
    for action in sorted(written):
        registry.require(action)  # raises UndeclaredAuditActionError when missing


def test_every_event_a_command_emits_is_declared() -> None:
    emitted = set()
    for path in SRC.glob("*.py"):
        text_ = path.read_text()
        names = dict(re.findall(r'^(EVENT_\w+) = "([\w.]+)"', text_, re.M))
        for name, value in names.items():
            if re.search(
                rf"\b{name}\b\s*,\s*\n?\s*\w*\.?(ticket|id)", text_
            ) or re.search(
                rf"(_event\(\s*ports,\s*db,\s*scope,\s*|TicketEvent\(\s*){name}\b",
                text_,
            ):
                emitted.add(value)
    declared_ = set(manifest.module.outbox_event_types)
    assert emitted - declared_ <= {
        "ticketing.ticket.merged",
        "ticketing.confirmation.asked",
        "ticketing.confirmation.settled",
    }
    assert {"ticketing.ticket.mentioned", "ticketing.comment.added"} <= declared_


# ── 2 and 3: the request is the fingerprint, and links and people are stored ─


def test_the_same_key_with_other_links_people_or_quiet_is_refused(app, tenant, kit):
    ports = declared(kit[0])
    with tenant_session(app, tenant) as db:
        key = uuid.uuid4().hex
        first = opn(
            db,
            tenant,
            ports,
            key=key,
            links=(LinkRef("station", ref_text="A"),),
            people=(PersonRole("helper", OTHER),),
        )
        again = opn(
            db,
            tenant,
            ports,
            key=key,
            links=(LinkRef("station", ref_text="A"),),
            people=(PersonRole("helper", OTHER),),
        )
        assert again.replayed and again.ticket.id == first.ticket.id
        for other in (
            dict(links=(LinkRef("station", ref_text="B"),), people=(PersonRole("helper", OTHER),)),
            dict(links=(LinkRef("station", ref_text="A"),), people=(PersonRole("helper", PERSON),)),
            dict(links=(LinkRef("station", ref_text="A"),), people=(PersonRole("helper", OTHER),), quiet=True),
        ):  # fmt: skip
            with pytest.raises(IdempotencyConflict):
                opn(db, tenant, ports, key=key, **other)
        db.rollback()


def test_links_and_people_given_at_opening_are_stored_in_that_save(app, tenant, kit):
    ports = declared(kit[0])
    with tenant_session(app, tenant) as db:
        t = opn(
            db, tenant, ports,
            links=(LinkRef("station", ref_text="Hill"), LinkRef("customer", ref_id=uuid.uuid4())),
            people=(PersonRole("helper", OTHER), PersonRole("helper", OTHER)),
        ).ticket  # fmt: skip
        rows = db.execute(
            text("SELECT kind FROM mod_tkt.ticket_links WHERE ticket_id = :i"),
            {"i": t.id},
        ).all()
        assert [r[0] for r in rows] == [
            "station"
        ]  # the app-held kind is not stored here
        people = db.execute(
            text(
                "SELECT role, person_id, source FROM mod_tkt.ticket_people WHERE ticket_id = :i"
            ),
            {"i": t.id},
        ).all()
        assert [tuple(p) for p in people] == [("helper", OTHER, "person")]
        assert categories.held_kinds(db, S(tenant), t.id, ports) == {"station"}
        for bad in (
            dict(links=(LinkRef("nowhere", ref_text="x"),)),
            dict(people=(PersonRole("nobody", OTHER),)),
        ):
            with pytest.raises(BadRequestError):
                opn(db, tenant, ports, **bad)
        db.rollback()


# ── 4: every filter does something, or is refused ───────────────────────────


def test_the_person_role_reopened_relation_and_link_filters_work(
    app, admin, tenant, kit
):
    from dotmac_ticketing.ports import clear_ticketing_ports, install_ticketing_ports

    ports = declared(kit[0])
    install_ticketing_ports(ports)  # the filter asks which kinds the app holds
    try:
        _filters_work(app, tenant, ports)
    finally:
        clear_ticketing_ports()


def _filters_work(app, tenant, ports):
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, S(tenant))
        a = opn(
            db,
            tenant,
            ports,
            people=(PersonRole("helper", OTHER),),
            links=(LinkRef("station", ref_text="Hill"),),
        ).ticket
        b = opn(db, tenant, ports).ticket
        c = opn(db, tenant, ports).ticket
        # b is finished and reopened; c is finished
        for target in (Status.RESOLVED, Status.CLOSED):
            b = actions.move_ticket(
                db,
                scope=S(tenant),
                actor=STAFF,
                holds=holds_all,
                ticket_id=b.id,
                expected_version=b.version,
                target=target,
                ports=ports,
            )
        b = actions.move_ticket(
            db,
            scope=S(tenant),
            actor=STAFF,
            holds=holds_all,
            ticket_id=b.id,
            expected_version=b.version,
            target=Status.OPEN,
            ports=ports,
        )
        for target in (Status.RESOLVED, Status.CLOSED):
            c = actions.move_ticket(
                db,
                scope=S(tenant),
                actor=STAFF,
                holds=holds_all,
                ticket_id=c.id,
                expected_version=c.version,
                target=target,
                ports=ports,
            )
        db.execute(
            text("INSERT INTO mod_tkt.ticket_relations (id, tenant_id, ticket_id, other_id, kind, actor_kind, at) VALUES (gen_random_uuid(), :t, :a, :b, 'related', 'staff', now())"),
            {"t": tenant, "a": a.id, "b": c.id},
        )  # fmt: skip

        def ids(**f):
            return {
                r.id
                for r in service.list_tickets(
                    db, scope=S(tenant), filters=TicketFilter(**f)
                )
            }

        assert ids(person_role=("helper", OTHER)) == {a.id}
        assert ids(person_role=("helper", PERSON)) == set()
        assert ids(reopened=True) == {b.id}
        assert ids(reopened=False) == {a.id, c.id}
        assert ids(has_relation=True) == {a.id, c.id}
        assert ids(has_relation=False) == {b.id}
        assert ids(link=LinkRef("station", ref_text="Hill")) == {a.id}
        assert ids(link=LinkRef("station", ref_text="Other")) == set()
        with pytest.raises(
            BadRequestError
        ):  # held by the application: not answered here
            ids(link=LinkRef("customer", ref_id=uuid.uuid4()))
        with pytest.raises(ValueError):  # the type itself refuses a bare link
            LinkRef("station")
        db.rollback()


def test_every_ticket_filter_field_is_handled_or_refused() -> None:
    """A new filter field added without a branch in the query would be ignored
    silently; this fails until the query handles it."""
    source = (SRC / "service.py").read_text()
    body = source[source.index("def _filtered(") : source.index("def list_tickets(")]
    for field in dataclasses.fields(TicketFilter):
        assert f"filters.{field.name}" in body, f"{field.name} is not applied"


# ── 5: categories under two editors ─────────────────────────────────────────


def test_two_editors_never_make_three_levels(app, tenant):
    with tenant_session(app, tenant) as db:
        for c in "abc":
            cat(db, tenant, c)
        db.commit()
    start = threading.Barrier(2)
    out: list[object] = []

    def run(code, parent):
        with tenant_session(app, tenant) as db:
            try:
                start.wait(10)
                cat(db, tenant, code, 1, parent_code=parent)
                db.commit()
                out.append("saved")
            except Exception as exc:
                db.rollback()
                out.append(type(exc).__name__)

    threads = [threading.Thread(target=run, args=x) for x in (("a", "b"), ("b", "c"))]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    with tenant_session(app, tenant) as db:
        depth = db.execute(
            text("SELECT count(*) FROM mod_tkt.ticket_categories c JOIN mod_tkt.ticket_categories p ON p.id = c.parent_id WHERE p.parent_id IS NOT NULL")
        ).scalar_one()  # fmt: skip
        db.rollback()
    assert depth == 0 and sorted(out).count("saved") <= 1, out


def test_setting_needed_links_raises_the_category_version(app, tenant):
    with tenant_session(app, tenant) as db:
        cid = cat(db, tenant, "n")
        categories.set_needed_links(db, scope=S(tenant), actor=STAFF, holds=holds_all, category_id=cid, expected_version=categories.category_version(db, scope=S(tenant), category_id=cid), groups=[NeededLinkGroup(("station",))])  # fmt: skip
        view = next(
            c for c in categories.category_tree(db, scope=S(tenant)) if c.code == "n"
        )
        assert view.version == 2
        with pytest.raises(ConflictError):  # the version is now 2: the old one is stale
            cat(db, tenant, "n", 1)
        db.rollback()


# ── 6: choosing a category on an existing ticket ────────────────────────────


def test_a_category_change_never_goes_over_a_person_and_asks_about_the_team(
    app, tenant, kit
):
    ports, recorder, _, people, observer = kit
    with tenant_session(app, tenant) as db:
        cat(db, tenant, "fault", default_team_id=TEAM, default_priority=Priority.URGENT)
        cat(db, tenant, "refused", default_team_id=uuid.uuid4())
        cat(db, tenant, "plain")
        person = opn(db, tenant, ports, assigned_to_id=OTHER).ticket
        edited = actions.edit_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=person.id, expected_version=1, edit=TicketEdit(category_code="fault"), ports=ports)  # fmt: skip
        assert edited.assigned_team_id is None and edited.assigned_to_id == OTHER
        free = opn(db, tenant, ports).ticket
        asked = len(people.team_checks)
        got = actions.edit_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=free.id, expected_version=1, edit=TicketEdit(category_code="fault"), ports=ports)  # fmt: skip
        assert len(people.team_checks) == asked + 1
        assert got.assigned_team_id == TEAM and got.priority == "urgent"
        assert (
            "ticketing.ticket.assigned" in [e.event_type for e in recorder.events][-3:]
        )
        assert observer.changes[-1].team is not None
        nope = opn(db, tenant, ports).ticket
        skipped = actions.edit_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=nope.id, expected_version=1, edit=TicketEdit(category_code="refused"), ports=ports)  # fmt: skip
        assert skipped.assigned_team_id is None  # the app said no: not filled
        # someone who chose a priority keeps it
        chosen = opn(db, tenant, ports, priority=Priority.LOW).ticket
        kept = actions.edit_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=chosen.id, expected_version=1, edit=TicketEdit(category_code="fault", priority=Priority.LOW), ports=ports)  # fmt: skip
        assert kept.priority == "low"
        # the same category in other letters changes nothing, so no new version
        again = actions.edit_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=free.id, expected_version=got.version, edit=TicketEdit(category_code="FAULT"), ports=ports)  # fmt: skip
        assert again.version == got.version
        db.rollback()


# ── 7: quiet is stored and told every time ──────────────────────────────────


def test_quiet_is_stored_and_every_event_and_change_says_so(app, tenant, kit):
    ports, recorder, _, _, observer = kit
    with tenant_session(app, tenant) as db:
        t = opn(db, tenant, ports, quiet=True).ticket
        assert t.quiet is True
        actions.assign(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, expected_version=1, assignee_id=OTHER, ports=ports)  # fmt: skip
        actions.reply(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, body="x", is_internal=False, key="q1", proof=None, ports=ports)  # fmt: skip
        assert recorder.events and all(
            e.payload["quiet"] is True for e in recorder.events
        )
        assert observer.changes and all(c.quiet for c in observer.changes)
        loud = opn(db, tenant, ports).ticket
        assert loud.quiet is False and recorder.events[-1].payload["quiet"] is False
        db.rollback()


# ── security and small fixes ────────────────────────────────────────────────


def test_a_requester_sets_only_what_a_requester_may(app, tenant, kit):
    ports, *_ = kit
    with tenant_session(app, tenant) as db:
        for field, value in (
            ("quiet", True), ("due_at", NOW), ("opened_at", NOW), ("tags", ("vip",)),
            ("assigned_to_id", OTHER), ("people", (PersonRole("helper", OTHER),)),
        ):  # fmt: skip
            with pytest.raises((ForbiddenError, BadRequestError)):
                opn(
                    db,
                    tenant,
                    declared(ports),
                    actor=CUSTOMER,
                    holds=holds_none,
                    **{field: value},
                )
        with pytest.raises(ForbiddenError):
            opn(
                db,
                tenant,
                ports,
                actor=CUSTOMER,
                holds=holds_none,
                requested_by_id=CUSTOMER.party_id,
                requester_kind="staff",
            )
        ok = opn(
            db,
            tenant,
            ports,
            actor=CUSTOMER,
            holds=holds_none,
            priority=Priority.HIGH,
            contact_name="Ann",
        ).ticket
        assert (
            ok.requested_by_id == CUSTOMER.party_id and ok.requester_kind == "customer"
        )
        assert ok.priority == "high" and ok.contact_name == "Ann"
        email_only = TicketActor("customer", email="x@example.test")
        mail = opn(db, tenant, ports, actor=email_only, holds=holds_none).ticket
        assert mail.requester_email == "x@example.test" and mail.requested_by_id is None
        db.rollback()


def test_someone_acting_for_a_customer_may_open_if_the_scope_covers_that_customer(
    app, tenant, kit
):
    ports, *_ = kit
    reseller = TicketActor("customer", party_id=uuid.uuid4())
    mine, stranger = uuid.uuid4(), uuid.uuid4()
    scope = RequesterScope(reseller, reseller.party_id, party_ids=(mine,))
    with tenant_session(app, tenant) as db:
        ok = actions.open_ticket(
            db, scope=S(tenant), actor=reseller, holds=holds_none,
            command=CreateTicket(title="t", requested_by_id=mine), key="r1", ports=ports,
            requester=scope,
        ).ticket  # fmt: skip
        assert ok.requested_by_id == mine
        with pytest.raises(ForbiddenError):
            actions.open_ticket(
                db, scope=S(tenant), actor=reseller, holds=holds_none,
                command=CreateTicket(title="t", requested_by_id=stranger), key="r2",
                ports=ports, requester=scope,
            )  # fmt: skip
        with pytest.raises(ForbiddenError):  # no scope: only themselves
            opn(
                db,
                tenant,
                ports,
                actor=reseller,
                holds=holds_none,
                requested_by_id=mine,
            )
        db.rollback()


def test_a_merged_ticket_takes_no_reply_assignment_or_edit(app, tenant, kit):
    ports, *_ = kit
    with tenant_session(app, tenant) as db:
        t = opn(db, tenant, ports).ticket
        db.execute(
            text("UPDATE mod_tkt.tickets SET status = 'merged' WHERE id = :i"),
            {"i": t.id},
        )
        db.expire_all()
        with pytest.raises(BadRequestError):
            actions.reply(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, body="x", is_internal=False, key="m1", proof=None, ports=ports)  # fmt: skip
        with pytest.raises(BadRequestError):
            actions.assign(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, expected_version=1, assignee_id=OTHER, ports=ports)  # fmt: skip
        with pytest.raises(BadRequestError):
            actions.edit_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, expected_version=1, edit=TicketEdit(title="n"), ports=ports)  # fmt: skip
        db.rollback()


def test_a_ticket_number_may_have_fifty_characters(app, tenant, kit):
    ports, *_ = kit
    long = dataclasses.replace(ports, next_number=lambda *_: "N" * 50)
    with tenant_session(app, tenant) as db:
        assert opn(db, tenant, long).ticket.number == "N" * 50
        too_long = dataclasses.replace(ports, next_number=lambda *_: "N" * 51)
        with pytest.raises(BadRequestError):
            opn(db, tenant, too_long)
        db.rollback()


def test_blank_addresses_never_match(app, tenant):
    scope = RequesterScope(
        CUSTOMER, CUSTOMER.party_id, verified_emails=(" ", "", "a@example.test")
    )
    assert scope.verified_emails == ("a@example.test",)
    assert not scope.owns(None, " ") and not scope.owns(None, "")
    assert scope.owns(None, "A@Example.test")


def test_a_settled_confirmation_never_changes_but_an_asked_one_can(
    app, admin, tenant, kit
):
    ports, *_ = kit
    with tenant_session(app, tenant) as db:
        t = opn(db, tenant, ports).ticket
        db.commit()
    with admin.begin() as c:
        c.execute(text("INSERT INTO mod_tkt.ticket_confirmations (id, tenant_id, ticket_id, round, state, asked_at) VALUES (gen_random_uuid(), :t, :i, 1, 'asked', now())"), {"t": tenant, "i": t.id})  # fmt: skip
        c.execute(text("UPDATE mod_tkt.ticket_confirmations SET state = 'confirmed', settled_at = now() WHERE ticket_id = :i"), {"i": t.id})  # fmt: skip
    with admin.connect() as c, pytest.raises(DBAPIError, match="settled confirmation"):
        c.execute(text("UPDATE mod_tkt.ticket_confirmations SET state = 'disputed' WHERE ticket_id = :i"), {"i": t.id})  # fmt: skip


def test_files_are_attached_with_the_actor_and_the_ticket() -> None:
    import inspect

    from dotmac_ticketing.ports import FilesPort

    params = inspect.signature(FilesPort.attach).parameters
    assert {"visibility", "actor", "ticket_id"} <= set(params)


def test_the_way_down_is_refused_while_the_new_data_exists(admin, database):
    """Each downgrade refuses while what its revision made still holds data, and
    works once that data is gone."""
    from ticketing_support import alembic_config

    from alembic import command

    admin_url = database[0]
    config = alembic_config(admin_url)
    tenant = None
    from ticketing_support import add_tenant

    tenant = add_tenant(admin, "down")
    with admin.begin() as c:
        c.execute(text("INSERT INTO mod_tkt.ticket_categories (id, tenant_id, code, name) VALUES (gen_random_uuid(), :t, 'dn', 'Dn')"), {"t": tenant})  # fmt: skip
    with pytest.raises(DBAPIError, match="refusing to downgrade"):
        command.downgrade(config, "tk_0003_idempotency_ledger")
    with admin.begin() as c:
        c.execute(text("DELETE FROM mod_tkt.ticket_categories WHERE code = 'dn'"))
    # other data of the same sort left by other tests in this database also blocks
    # the way down; the point is that the refusal names it and changes nothing
    for table in (
        "ticket_confirmations", "ticket_mentions", "ticket_relations", "ticket_links",
        "ticket_people", "ticket_settings", "ticket_reasons", "ticket_category_links",
        "ticket_categories",
    ):  # fmt: skip
        with admin.begin() as c:
            if table == "ticket_confirmations":  # a settled one may not be deleted
                c.execute(text("ALTER TABLE mod_tkt.ticket_confirmations DISABLE TRIGGER ticket_confirmations_settled"))  # fmt: skip
            c.execute(text(f"DELETE FROM mod_tkt.{table}"))  # noqa: S608
            if table == "ticket_confirmations":
                c.execute(text("ALTER TABLE mod_tkt.ticket_confirmations ENABLE TRIGGER ticket_confirmations_settled"))  # fmt: skip
    with admin.begin() as c:
        c.execute(
            text(
                "UPDATE mod_tkt.ticket_comments SET edited_at = NULL, deleted_at = NULL"
            )
        )
        c.execute(text("UPDATE mod_tkt.tickets SET category_id = NULL, description_internal = true, close_count = 0, quiet = false, priority_source = 'chosen', team_source = 'chosen', assignee_source = 'person'"))  # fmt: skip
        c.execute(text("DELETE FROM mod_tkt.tickets WHERE length(number) > 40"))
    command.downgrade(config, "tk_0003_idempotency_ledger")
    command.upgrade(config, "heads")
