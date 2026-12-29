# ruff: noqa: F811
"""What a requester sees: own tickets only, staff-only things never."""

from __future__ import annotations

import dataclasses
import uuid

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, NotFoundError
from dotmac_ticketing import actions, conversation, customer
from dotmac_ticketing.contracts import FileRef, RequesterScope, TicketActor
from test_conversation_pg import (  # noqa: F401  (fixtures)
    STAFF,
    _edit,
    _reasons,
    _reply,
    _ticket,
    admin,
    app,
    database,
    holds_all,
    kit,
    tenant,
)
from ticketing_support import tenant_session

ME = TicketActor("customer", party_id=uuid.uuid4())
OTHER = TicketActor("customer", party_id=uuid.uuid4())
BY_MAIL = TicketActor("customer", email="Someone@Example.test")


def _scope_of(actor, verified=()):
    return RequesterScope(actor, actor.party_id, tuple(verified))


def _list(db, scope, actor, verified=(), **kw):
    return customer.customer_tickets(
        db, scope=scope, requester=_scope_of(actor, verified), **kw
    )


def _one(db, scope, ticket_id, actor, ports, verified=()):
    return customer.customer_ticket(
        db,
        scope=scope,
        requester=_scope_of(actor, verified),
        ticket_id=ticket_id,
        ports=ports,
    )


def _mine(db, scope, ports, who=ME, **fields):
    return _ticket(db, scope, ports, requested_by_id=who.party_id, **fields)


def test_customer_never_sees_notes_or_hidden_description(app, tenant, kit):
    ports, _, _files = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _mine(db, scope, ports, description="secret detail")
        t.description_internal = True
        _reply(db, scope, ports, t, "public one")
        note = _reply(db, scope, ports, t, "staff note", internal=True)
        gone = _reply(db, scope, ports, t, "taken back")
        shown, hidden, own = (FileRef(uuid.uuid4()) for _ in range(3))
        _reply(db, scope, ports, t, "with file", files=[shown])
        _reply(db, scope, ports, t, "note file", internal=True, files=[hidden])
        db.refresh(t)
        conversation.attach_files(
            db,
            scope=scope,
            actor=STAFF,
            holds=holds_all,
            ticket_id=t.id,
            expected_version=t.version,
            comment_id=None,
            refs=[own],
            key="own-1",
            ports=ports,
        )
        db.refresh(t)
        conversation.delete_comment(
            db,
            scope=scope,
            actor=STAFF,
            holds=holds_all,
            ticket_id=t.id,
            expected_version=t.version,
            comment_id=gone.comment.id,
            ports=ports,
        )
        view = _one(db, scope, t.id, ME, ports)
        assert view.description is None and view.description_hidden
        assert [c.body for c in view.comments] == ["public one", "with file"]
        assert note.comment.id not in {c.id for c in view.comments}
        assert {r.file_id for rs in view.files.values() for r in rs} == {shown.file_id}
        t.description_internal = False
        db.flush()
        again = _one(db, scope, t.id, ME, ports)
        assert again.description == "secret detail" and not again.description_hidden
        assert {r.file_id for rs in again.files.values() for r in rs} == {
            shown.file_id,
            own.file_id,
        }
        db.rollback()


def test_count_matches_filtered_rows(app, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        for _ in range(5):
            _mine(db, scope, ports)
        for _ in range(3):
            _mine(db, scope, ports, who=OTHER)
        _ticket(db, scope, ports)  # nobody's
        seen = []
        for n in (1, 2, 3):
            page = _list(db, scope, ME, page=n, per_page=2)
            assert page.total == 5
            seen += [r.id for r in page.rows]
        assert len(seen) == len(set(seen)) == 5
        past = _list(db, scope, ME, page=4, per_page=2)
        assert past.rows == () and past.total == 5
        db.rollback()


def test_a_ticket_that_is_not_yours_is_not_found(app, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _mine(db, scope, ports, who=OTHER)
        with pytest.raises(NotFoundError):
            _one(db, scope, t.id, ME, ports)
        with pytest.raises(NotFoundError):
            _one(db, scope, uuid.uuid4(), ME, ports)
        db.rollback()


def test_two_customers_with_the_same_address_see_only_their_own(app, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    shared = "family@example.test"
    with tenant_session(app, tenant) as db:
        mine = _mine(db, scope, ports, requester_email=shared)
        theirs = _mine(db, scope, ports, who=OTHER, requester_email=shared)
        got = {r.id for r in _list(db, scope, ME, [shared]).rows}
        assert got == {mine.id} and theirs.id not in got
        with pytest.raises(NotFoundError):
            _one(db, scope, theirs.id, ME, ports, [shared])
        db.rollback()


def test_an_unverified_address_shows_nothing(app, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _ticket(db, scope, ports, requester_email="someone@example.test")
        assert _list(db, scope, BY_MAIL).total == 0
        assert _list(db, scope, BY_MAIL, ["else@example.test"]).total == 0
        assert _list(db, scope, BY_MAIL, [""]).total == 0
        db.rollback()


def test_a_ticket_without_a_party_is_matched_by_a_verified_address_only(
    app, tenant, kit
):
    ports, *_ = kit
    scope = TenantScope(tenant)
    verified = ["someone@example.test"]
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports, requester_email="someone@example.test")
        _ticket(db, scope, ports, requester_email="else@example.test")
        _ticket(db, scope, ports)  # no party, no address
        page = _list(db, scope, BY_MAIL, verified)
        assert [r.id for r in page.rows] == [t.id] and page.total == 1
        assert _one(db, scope, t.id, BY_MAIL, ports, verified).ticket.id == t.id
        with pytest.raises(NotFoundError):
            _one(db, scope, t.id, BY_MAIL, ports)
        db.rollback()


def test_address_case_and_spaces_do_not_matter(app, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _ticket(db, scope, ports, requester_email="Someone@Example.TEST")
        got = {
            r.id for r in _list(db, scope, BY_MAIL, ["  someone@EXAMPLE.test "]).rows
        }
        assert got == {t.id}
        db.rollback()


def test_the_database_filter_agrees_with_the_scopes_own_rule(app, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        made = [
            _mine(db, scope, ports),
            _mine(db, scope, ports, who=OTHER, requester_email="a@example.test"),
            _ticket(db, scope, ports, requester_email="A@Example.test"),
            _ticket(db, scope, ports, requester_email="b@example.test"),
            _ticket(db, scope, ports),
        ]
        for verified in (
            (),
            ("a@example.test",),
            (" A@EXAMPLE.TEST ", "b@example.test"),
        ):
            requester = RequesterScope(ME, ME.party_id, verified)
            got = {
                r.id
                for r in customer.customer_tickets(
                    db, scope=scope, requester=requester, per_page=100
                ).rows
            }
            want = {
                t.id
                for t in made
                if requester.owns(t.requested_by_id, t.requester_email)
            }
            assert got == want, verified
        db.rollback()


def test_staff_and_other_tenants_get_nothing(app, admin, tenant, kit):
    from ticketing_support import add_tenant

    ports, *_ = kit
    scope = TenantScope(tenant)
    other = add_tenant(admin, "cust-other")
    with tenant_session(app, tenant) as db:
        t = _mine(db, scope, ports)
        db.commit()
    with tenant_session(app, tenant) as db:
        staff = RequesterScope(STAFF, STAFF.party_id)
        assert customer.customer_tickets(db, scope=scope, requester=staff).total == 0
        with pytest.raises(NotFoundError):
            customer.customer_ticket(
                db, scope=scope, requester=staff, ticket_id=t.id, ports=ports
            )
    with tenant_session(app, other) as db:
        assert _list(db, TenantScope(other), ME).total == 0
    with tenant_session(app, tenant) as db:
        with pytest.raises(BadRequestError):
            _list(db, scope, ME, page=0)


def test_the_result_types_carry_no_staff_only_field():
    banned = {
        "assigned_to_id",
        "assigned_team_id",
        "tags",
        "contact_name",
        "contact_email",
        "contact_phone",
        "contact_address",
        "opened_by_id",
        "opener_kind",
        "description_internal",
        "is_internal",
        "category_id",
        "version",
        "requested_by_id",
        "requester_email",
        "resolution_text",
        "author_id",
        "deleted_at",
        "deleted_by_id",
        "edited_by_id",
    }
    for cls in (
        customer.CustomerTicketRow,
        customer.CustomerTicketPage,
        customer.CustomerComment,
        customer.CustomerTicketView,
    ):
        assert not banned & {f.name for f in dataclasses.fields(cls)}, cls


def test_an_edited_comment_shows_its_new_text_and_edit_time(app, tenant, kit):
    ports, *_ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _mine(db, scope, ports)
        c = _reply(db, scope, ports, t, "first")
        _edit(db, scope, ports, t, c.comment.id, "second")
        view = _one(db, scope, t.id, ME, ports)
        assert [(x.body, x.edited_at is not None) for x in view.comments] == [
            ("second", True)
        ]
        assert actions  # the module under test is wired through actions.reply
        db.rollback()


def test_what_a_customer_sees_equals_what_todays_sub_code_gave(app, tenant, kit):
    """data/sub_customer.json is today's Sub code (app API and portal) run over
    the same made-up tickets. Visibility, description and comments must agree."""
    import json
    from pathlib import Path

    here = Path(__file__).parent / "data"
    cases = json.loads((here / "customer_cases.json").read_text())
    sub = json.loads((here / "sub_customer.json").read_text())
    ports, *_ = kit
    scope = TenantScope(tenant)
    who = {
        "me": TicketActor("customer", party_id=uuid.uuid4()),
        "me2": TicketActor("customer", party_id=uuid.uuid4()),
        "other": TicketActor("customer", party_id=uuid.uuid4()),
    }
    with tenant_session(app, tenant) as db:
        made = {}
        for case in cases["tickets"]:
            owner = who.get(case["owner"])
            t = _ticket(
                db,
                scope,
                ports,
                requested_by_id=owner.party_id if owner else None,
                description=case["description"],
            )
            t.description_internal = case["description_internal"]
            db.flush()
            for c in case["comments"]:
                _reply(db, scope, ports, t, c["body"], internal=c["internal"])
            made[case["name"]] = t
        titles = {t.id: name for name, t in made.items()}
        # The app: one party. The portal: the customer's several.
        for surface, parties in (
            ("app", (who["me"].party_id,)),
            ("portal", (who["me"].party_id, who["me2"].party_id)),
        ):
            requester = RequesterScope(who["me"], None, party_ids=parties)
            listed = customer.customer_tickets(
                db, scope=scope, requester=requester, per_page=100
            )
            assert sorted(titles[r.id] for r in listed.rows) == sub[surface]["list"], (
                surface
            )
            for name, t in made.items():
                expected = sub[surface][name]
                if not expected["visible"]:
                    with pytest.raises(NotFoundError):
                        customer.customer_ticket(
                            db,
                            scope=scope,
                            requester=requester,
                            ticket_id=t.id,
                            ports=ports,
                        )
                    continue
                view = customer.customer_ticket(
                    db, scope=scope, requester=requester, ticket_id=t.id, ports=ports
                )
                assert (view.description or None) == (
                    expected["description"] or None
                ), (surface, name)
                assert [c.body for c in view.comments] == expected["comments"], (
                    surface,
                    name,
                )
        verdicts = {d["verdict"] for d in cases["differences"]}
        assert verdicts <= {"wanted", "fault", "decide"}
        db.rollback()
