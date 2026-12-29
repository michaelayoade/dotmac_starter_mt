# ruff: noqa: E501, F811, C408  (long lines kept whole by `# fmt: skip`; fixtures imported)
"""Findings of the independent re-review of the core files, each as a test."""

from __future__ import annotations

import uuid

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import ConflictError, ForbiddenError
from dotmac_ticketing import actions, categories, confirmation
from dotmac_ticketing.contracts import (
    CreateTicket,
    NeededLinkGroup,
    RequesterScope,
    SaveCategory,
    TicketActor,
)
from dotmac_ticketing.lifecycle import Status
from test_core_ports_pg import (  # noqa: F401  (fixtures and helpers)
    CUSTOMER,
    OTHER,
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


def S(tenant):
    return TenantScope(tenant)


def open_as(db, tenant, ports, actor, requester=None, **fields):
    return actions.open_ticket(
        db, scope=S(tenant), actor=actor, holds=holds_none,
        command=CreateTicket(**{"title": "t", **fields}), key=uuid.uuid4().hex,
        ports=ports, requester=requester,
    ).ticket  # fmt: skip


def test_a_requester_writes_no_identity_the_application_did_not_verify(
    app, tenant, kit
):
    ports = kit[0]
    me = TicketActor("customer", party_id=uuid.uuid4(), email="me@example.test")
    covered = uuid.uuid4()
    reseller = TicketActor(
        "customer", party_id=uuid.uuid4(), email="reseller@example.test"
    )
    scope = RequesterScope(
        reseller, reseller.party_id, ("billing@example.test",), (covered,)
    )
    with tenant_session(app, tenant) as db:
        with pytest.raises(ForbiddenError):  # own id, someone else's address
            open_as(db, tenant, ports, me, requested_by_id=me.party_id, requester_email="victim@example.test")  # fmt: skip
        with pytest.raises(ForbiddenError):  # a reseller storing "staff"
            open_as(db, tenant, ports, reseller, scope, requested_by_id=covered, requester_kind="staff")  # fmt: skip
        with pytest.raises(ForbiddenError):  # any address
            open_as(db, tenant, ports, reseller, scope, requested_by_id=covered, requester_email="anyone@example.test")  # fmt: skip
        with pytest.raises(ForbiddenError):
            open_as(db, tenant, ports, me, requester_kind="system")
        ok = open_as(db, tenant, ports, me, requested_by_id=me.party_id, requester_email="ME@example.test")  # fmt: skip
        assert ok.requested_by_id == me.party_id
        ok2 = open_as(db, tenant, ports, reseller, scope, requested_by_id=covered, requester_email="billing@example.test")  # fmt: skip
        assert ok2.requested_by_id == covered
        db.rollback()


def test_needed_links_take_an_expected_version(app, tenant):
    with tenant_session(app, tenant) as db:
        cid = categories.save_category(db, scope=S(tenant), actor=STAFF, holds=holds_all, category=SaveCategory(code="nv", name="N"), expected_version=None)  # fmt: skip
        v = categories.category_version(db, scope=S(tenant), category_id=cid)
        kw = dict(scope=S(tenant), actor=STAFF, holds=holds_all, category_id=cid, groups=[NeededLinkGroup(("a",))])  # fmt: skip
        with pytest.raises(ConflictError):
            categories.set_needed_links(db, expected_version=v + 5, **kw)
        categories.set_needed_links(db, expected_version=v, **kw)
        assert (
            categories.category_version(db, scope=S(tenant), category_id=cid) == v + 1
        )
        with pytest.raises(ConflictError):  # the old version is stale now
            categories.set_needed_links(db, expected_version=v, **{**kw, "groups": [NeededLinkGroup(("b",))]})  # fmt: skip
        db.rollback()


def test_move_ticket_passes_its_ports_to_the_withdrawal(app, tenant, kit, monkeypatch):
    ports = kit[0]
    seen = []
    monkeypatch.setattr(confirmation, "after_move", lambda db, **kw: seen.append(kw.get("ports")))  # fmt: skip
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, S(tenant))
        t = actions.open_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, command=CreateTicket(title="t"), key=uuid.uuid4().hex, ports=ports).ticket  # fmt: skip
        actions.move_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, expected_version=1, target=Status.RESOLVED, ports=ports)  # fmt: skip
        assert seen == [ports]
        db.rollback()


def test_a_category_team_is_asked_about_as_a_rule_also_when_a_customer_opens(
    app, tenant, kit
):
    ports, _, _, people, _ = kit
    with tenant_session(app, tenant) as db:
        categories.save_category(db, scope=S(tenant), actor=STAFF, holds=holds_all, category=SaveCategory(code="fill", name="F", default_team_id=TEAM), expected_version=None)  # fmt: skip
        asked = len(people.team_checks)
        t = open_as(db, tenant, ports, CUSTOMER, requested_by_id=CUSTOMER.party_id, category_code="fill")  # fmt: skip
        assert t.assigned_team_id == TEAM
        assert [c.source for c in people.team_checks[asked:]] == ["rule"]
        db.rollback()


def test_bad_links_at_open_get_a_named_refusal(app, tenant, kit):
    import dataclasses

    from dotmac_kernel.exceptions import BadRequestError
    from dotmac_ticketing.contracts import LinkKind, LinkRef

    ports = dataclasses.replace(kit[0], link_kinds=(LinkKind("station", "Station"),))
    with tenant_session(app, tenant) as db:
        with pytest.raises(BadRequestError, match="given twice"):
            open_as_staff(db, tenant, ports, links=(LinkRef("station", ref_text="s1"), LinkRef("station", ref_text="s1")))  # fmt: skip
        with pytest.raises(BadRequestError, match="at most 180"):
            open_as_staff(db, tenant, ports, links=(LinkRef("station", ref_text="x" * 181),))  # fmt: skip
        open_as_staff(
            db, tenant, ports, links=(LinkRef("station", ref_text="x" * 180),)
        )
        db.rollback()


def open_as_staff(db, tenant, ports, **fields):
    return actions.open_ticket(
        db, scope=S(tenant), actor=STAFF, holds=holds_all,
        command=CreateTicket(title="t", **fields), key=uuid.uuid4().hex, ports=ports,
    ).ticket  # fmt: skip


def test_every_waiting_status_needs_a_reason_when_the_setting_says_so(app, tenant, kit):
    from dotmac_kernel.exceptions import BadRequestError

    ports = kit[0]
    with tenant_session(app, tenant) as db:
        for target in (
            Status.PENDING,
            Status.WAITING_ON_CUSTOMER,
            Status.ON_HOLD,
            Status.CANCELLED,
        ):
            t = open_as_staff(db, tenant, ports)
            with pytest.raises(BadRequestError, match="reason is needed"):
                actions.move_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, expected_version=1, target=target, ports=ports)  # fmt: skip
            with pytest.raises(BadRequestError, match="reason is needed"):
                actions.move_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, expected_version=1, target=target, reason="  ", ports=ports)  # fmt: skip
        db.rollback()
