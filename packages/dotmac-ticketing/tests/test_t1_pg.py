"""T1 on real PostgreSQL: categories (one list, two levels, needed links),
reasons as tenant data, and the tenant settings."""

# ruff: noqa: E501, F811  (long lines kept whole by `# fmt: skip`; fixtures imported)
from __future__ import annotations

import dataclasses
import uuid

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from dotmac_ticketing import actions, categories, reasons, service
from dotmac_ticketing import settings as tenant_settings
from dotmac_ticketing.contracts import (
    CategorySaved,
    CreateTicket,
    LinkKind,
    LinkRef,
    MissingNeededLinks,
    NeededLinkGroup,
    Priority,
    SaveCategory,
    SaveReason,
    Status,
    TicketEdit,
    TicketFilter,
    TicketSettings,
)
from dotmac_ticketing.vocabulary import UnknownReasonError
from test_core_ports_pg import (  # noqa: F401  (fixtures and helpers)
    CUSTOMER,
    OTHER,
    PERSON,
    STAFF,
    TEAM,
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


def _scope(tenant):
    return TenantScope(tenant)


def _cat(db, tenant, code="fault", **kw):
    return categories.save_category(
        db, scope=_scope(tenant), actor=STAFF, holds=holds_all,
        category=SaveCategory(code=code, name=code.title(), **kw),
    )  # fmt: skip


def _open(db, tenant, ports, actor=STAFF, holds=holds_all, **fields):
    return actions.open_ticket(
        db, scope=_scope(tenant), actor=actor, holds=holds,
        command=CreateTicket(**{"title": "t", **fields}), key=uuid.uuid4().hex, ports=ports,
    ).ticket  # fmt: skip


def test_two_levels_at_most(app, tenant, kit):
    _ports, *_ = kit
    with tenant_session(app, tenant) as db:
        _cat(db, tenant, "top")
        _cat(db, tenant, "mid", parent_code="top")
        with pytest.raises(BadRequestError):
            _cat(db, tenant, "low", parent_code="mid")  # a third level
        with pytest.raises(BadRequestError):  # a parent with children becoming a child
            _cat(db, tenant, "top2")
            _cat(db, tenant, "x", parent_code="top2")
            categories.save_category(
                db, scope=_scope(tenant), actor=STAFF, holds=holds_all,
                category=SaveCategory(code="top2", name="T", parent_code="top"),
                expected_version=1,
            )  # fmt: skip
        tree = categories.category_tree(db, scope=_scope(tenant))
        top = next(c for c in tree if c.code == "top")
        assert [c.code for c in top.children] == ["mid"]
        assert top.children[0].parent_code == "top"
        db.rollback()


def test_a_category_is_changed_only_with_its_version_and_by_administrators(app, tenant):
    with tenant_session(app, tenant) as db:
        _cat(db, tenant, "a")
        with pytest.raises(BadRequestError):  # exists: needs the version
            _cat(db, tenant, "a")
        with pytest.raises(ConflictError):
            categories.save_category(
                db, scope=_scope(tenant), actor=STAFF, holds=holds_all,
                category=SaveCategory(code="a", name="A2"), expected_version=7,
            )  # fmt: skip
        with pytest.raises(ForbiddenError):
            categories.save_category(
                db, scope=_scope(tenant), actor=STAFF, holds=holds_none,
                category=SaveCategory(code="b", name="B"),
            )  # fmt: skip
        with pytest.raises(ForbiddenError):
            categories.save_category(
                db, scope=_scope(tenant), actor=CUSTOMER, holds=holds_all,
                category=SaveCategory(code="b", name="B"),
            )  # fmt: skip
        db.rollback()


def test_the_wiring_hears_added_changed_and_retired_with_the_hours(app, tenant, kit):
    ports, *_ = kit
    heard: list[CategorySaved] = []

    class Hook:
        def saved(self, db, scope, event):
            heard.append(event)

    import dataclasses

    wired = dataclasses.replace(ports, categories=Hook())
    with tenant_session(app, tenant) as db:
        cid = categories.save_category(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all, ports=wired,
            category=SaveCategory(code="f", name="F", response_hours=4, resolution_hours=24),
        )  # fmt: skip
        categories.save_category(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all, ports=wired,
            category=SaveCategory(code="f", name="F2"), expected_version=1,
        )  # fmt: skip
        categories.save_category(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all, ports=wired,
            category=SaveCategory(code="f", name="F2", active=False), expected_version=2,
        )  # fmt: skip
        db.rollback()
    assert [(e.change, e.version) for e in heard] == [
        ("added", 1), ("changed", 2), ("retired", 3)
    ]  # fmt: skip
    assert heard[0].category_id == cid
    assert (heard[0].response_hours, heard[0].resolution_hours) == (4, 24)


def test_category_fills_only_empty_team_and_priority(app, tenant, kit):
    ports, *_ = kit
    with tenant_session(app, tenant) as db:
        _cat(db, tenant, "fault", default_priority=Priority.HIGH, default_team_id=TEAM)
        empty = _open(db, tenant, ports, category_code="fault")
        assert (empty.priority, empty.assigned_team_id) == ("high", TEAM)
        chosen = _open(
            db, tenant, ports, category_code="fault", priority=Priority.LOW,
            assigned_team_id=TEAM,
        )  # fmt: skip
        assert chosen.priority == "low"
        plain = _open(db, tenant, ports)
        assert plain.priority == "medium" and plain.category_id is None
        # a person given: no team is filled in over them
        person = _open(db, tenant, ports, category_code="fault", assigned_to_id=PERSON)
        assert person.assigned_team_id is None
        db.rollback()


def test_inactive_category_cannot_be_chosen_but_stays_on_old_tickets(app, tenant, kit):
    ports, *_ = kit
    with tenant_session(app, tenant) as db:
        _cat(db, tenant, "old")
        t = _open(db, tenant, ports, category_code="old")
        categories.save_category(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all,
            category=SaveCategory(code="old", name="Old", active=False), expected_version=1,
        )  # fmt: skip
        with pytest.raises(BadRequestError):
            _open(db, tenant, ports, category_code="old")
        # the ticket that has it can still be edited, and keeps it
        edited = actions.edit_ticket(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=t.version,
            edit=TicketEdit(title="new title", category_code="old"), ports=ports,
        )  # fmt: skip
        assert edited.category_id == t.category_id
        with pytest.raises(BadRequestError):
            _open(db, tenant, ports, category_code="nope")
        db.rollback()


def test_needed_link_missing_names_the_kinds_and_one_of_a_group_is_enough(
    app, tenant, kit
):
    ports = dataclasses.replace(
        kit[0],
        link_kinds=(LinkKind("site", "Site"), LinkKind("tower", "Tower"), LinkKind("account", "Account")),
    )  # fmt: skip
    with tenant_session(app, tenant) as db:
        cid = _cat(db, tenant, "site-work")
        categories.set_needed_links(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all, category_id=cid, expected_version=categories.category_version(db, scope=_scope(tenant), category_id=cid),
            groups=[NeededLinkGroup(("site", "tower")), NeededLinkGroup(("account",))],
        )  # fmt: skip
        with pytest.raises(MissingNeededLinks) as refused:
            _open(db, tenant, ports, category_code="site-work")
        text = str(refused.value)
        assert "site or tower" in text and "account" in text
        with pytest.raises(MissingNeededLinks) as partial:
            _open(db, tenant, ports, category_code="site-work",
                  links=(LinkRef("tower", ref_text="Hill"),))  # fmt: skip
        assert [g.kinds for g in partial.value.groups] == [("account",)]
        ok = _open(
            db, tenant, ports, category_code="site-work",
            links=(LinkRef("tower", ref_text="Hill"), LinkRef("account", ref_text="A1")),
        )  # fmt: skip
        assert ok.category_id == cid
        tree = categories.category_tree(db, scope=_scope(tenant))
        assert tree[0].needed == (
            NeededLinkGroup(("account",)),
            NeededLinkGroup(("site", "tower")),
        ) or {g.kinds for g in tree[0].needed} == {("site", "tower"), ("account",)}
        with pytest.raises(BadRequestError):  # a kind in two groups
            categories.set_needed_links(
                db, scope=_scope(tenant), actor=STAFF, holds=holds_all, category_id=cid, expected_version=categories.category_version(db, scope=_scope(tenant), category_id=cid),
                groups=[NeededLinkGroup(("a",)), NeededLinkGroup(("a",))],
            )  # fmt: skip
        with pytest.raises(NotFoundError):
            categories.set_needed_links(
                db, scope=_scope(tenant), actor=STAFF, holds=holds_all,
                category_id=uuid.uuid4(), expected_version=1, groups=[],
            )  # fmt: skip
        db.rollback()


def test_choosing_a_category_on_edit_checks_links_and_writes_history(
    app, admin, tenant, kit
):
    ports, _, _, _, observer = kit
    with tenant_session(app, tenant) as db:
        cid = _cat(db, tenant, "needs-site")
        categories.set_needed_links(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all, category_id=cid, expected_version=categories.category_version(db, scope=_scope(tenant), category_id=cid),
            groups=[NeededLinkGroup(("site",))],
        )  # fmt: skip
        _cat(db, tenant, "plain")
        t = _open(db, tenant, ports)
        with pytest.raises(MissingNeededLinks):
            actions.edit_ticket(
                db, scope=_scope(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id,
                expected_version=1, edit=TicketEdit(category_code="needs-site"), ports=ports,
            )  # fmt: skip
        edited = actions.edit_ticket(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=1, edit=TicketEdit(category_code="plain"), ports=ports,
        )  # fmt: skip
        told = observer.changes[-1]
        assert told.category is not None
        assert (told.category.before, told.category.after) == (None, "plain")
        again = actions.edit_ticket(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=edited.version, edit=TicketEdit(category_code=None), ports=ports,
        )  # fmt: skip
        assert again.category_id is None
        assert (observer.changes[-1].category.before, observer.changes[-1].category.after) == ("plain", None)  # fmt: skip
        fields = {
            c.field
            for c in service.list_ticket_changes(
                db, scope=_scope(tenant), ticket_id=t.id
            )
        }
        assert "category" in fields
        db.rollback()


def test_filter_by_parent_finds_children(app, tenant, kit):
    ports, *_ = kit
    with tenant_session(app, tenant) as db:
        _cat(db, tenant, "network")
        _cat(db, tenant, "fibre", parent_code="network")
        _cat(db, tenant, "billing")
        a = _open(db, tenant, ports, category_code="fibre")
        b = _open(db, tenant, ports, category_code="network")
        _open(db, tenant, ports, category_code="billing")
        rows = service.list_tickets(
            db, scope=_scope(tenant), filters=TicketFilter(category_code="network")
        )
        assert {r.id for r in rows} == {a.id, b.id}
        only = service.list_tickets(
            db, scope=_scope(tenant), filters=TicketFilter(category_code="fibre")
        )
        assert [r.id for r in only] == [a.id]
        db.rollback()


def test_required_for_requesters_only(app, tenant, kit):
    ports, *_ = kit
    with tenant_session(app, tenant) as db:
        _cat(db, tenant, "any")
        tenant_settings.save_settings(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all,
            settings=TicketSettings(category_required="requesters"), expected_version=1,
        )  # fmt: skip
        assert _open(db, tenant, ports).category_id is None  # staff: not required
        with pytest.raises(BadRequestError):
            _open(db, tenant, ports, actor=CUSTOMER, holds=holds_none,
                  requested_by_id=CUSTOMER.party_id, requester_kind="customer")  # fmt: skip
        ok = _open(db, tenant, ports, actor=CUSTOMER, holds=holds_none,
                   requested_by_id=CUSTOMER.party_id, requester_kind="customer",
                   category_code="any")  # fmt: skip
        assert ok.category_id is not None
        tenant_settings.save_settings(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all,
            settings=TicketSettings(category_required="always"), expected_version=2,
        )  # fmt: skip
        with pytest.raises(BadRequestError):
            _open(db, tenant, ports)
        db.rollback()


def test_a_same_key_replay_returns_the_same_ticket_with_a_category(app, tenant, kit):
    ports, *_ = kit
    with tenant_session(app, tenant) as db:
        _cat(db, tenant, "fault", default_priority=Priority.URGENT)
        key = uuid.uuid4().hex

        def go():
            return actions.open_ticket(
                db, scope=_scope(tenant), actor=STAFF, holds=holds_all,
                command=CreateTicket(title="t", category_code="fault"), key=key, ports=ports,
            )  # fmt: skip

        first, second = go(), go()
        assert second.replayed and second.ticket.id == first.ticket.id
        assert first.ticket.priority == "urgent"
        db.rollback()


# ── reasons ─────────────────────────────────────────────────────────────────


def test_a_tenant_reason_is_accepted_for_its_statuses_only_and_can_be_retired(
    app, tenant, kit
):
    ports, *_ = kit
    with tenant_session(app, tenant) as db:
        t = _open(db, tenant, ports)
        rid = reasons.save_reason(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all,
            reason=SaveReason("awaiting_permit", "Awaiting permit", (Status.ON_HOLD,)),
        )  # fmt: skip
        moved = actions.move_ticket(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=1, target=Status.OPEN, ports=ports,
        )  # fmt: skip
        held = actions.move_ticket(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=moved.version, target=Status.ON_HOLD,
            reason="awaiting_permit", ports=ports,
        )  # fmt: skip
        assert held.status_reason == "awaiting_permit"
        assert "awaiting_permit" in [
            r.code
            for r in reasons.reasons_for(
                db, scope=_scope(tenant), status=Status.ON_HOLD
            )
        ]
        assert "awaiting_permit" not in [
            r.code
            for r in reasons.reasons_for(db, scope=_scope(tenant), status=Status.OPEN)
        ]
        # a retired reason can no longer be chosen
        reasons.save_reason(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all, expected_version=1,
            reason=SaveReason("awaiting_permit", "Awaiting permit", (Status.ON_HOLD,), active=False),
        )  # fmt: skip
        back = actions.move_ticket(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=held.version, target=Status.OPEN, ports=ports,
        )  # fmt: skip
        with pytest.raises(BadRequestError):
            actions.move_ticket(
                db, scope=_scope(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id,
                expected_version=back.version, target=Status.ON_HOLD,
                reason="awaiting_permit", ports=ports,
            )  # fmt: skip
        assert rid
        db.rollback()


def test_reasons_need_a_status_a_label_and_administer(app, tenant):
    with tenant_session(app, tenant) as db:
        for bad in (
            SaveReason("x", "X", ()),
            SaveReason("", "X", (Status.OPEN,)),
            SaveReason("x", " ", (Status.OPEN,)),
            SaveReason("x", "X", (Status.MERGED,)),
        ):
            with pytest.raises(BadRequestError):
                reasons.save_reason(
                    db, scope=_scope(tenant), actor=STAFF, holds=holds_all, reason=bad
                )
        with pytest.raises(ForbiddenError):
            reasons.save_reason(
                db, scope=_scope(tenant), actor=STAFF, holds=holds_none,
                reason=SaveReason("x", "X", (Status.OPEN,)),
            )  # fmt: skip
        with pytest.raises(UnknownReasonError):
            reasons.resolve_reason(db, _scope(tenant), "never_declared", Status.OPEN)
        db.rollback()


def test_a_code_declared_reason_still_works_until_the_tenant_retires_it(
    app, tenant, kit
):
    from dotmac_ticketing.vocabulary import CORE_REASONS

    _ports, *_ = kit
    spec = next(r for r in CORE_REASONS if Status.ON_HOLD in r.statuses)
    with tenant_session(app, tenant) as db:
        assert (
            reasons.resolve_reason(db, _scope(tenant), spec.code, Status.ON_HOLD)
            == spec.code
        )
        reasons.save_reason(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all,
            reason=SaveReason(spec.code, "Off", (Status.ON_HOLD,), active=False),
        )  # fmt: skip
        with pytest.raises(UnknownReasonError):
            reasons.resolve_reason(db, _scope(tenant), spec.code, Status.ON_HOLD)
        db.rollback()


def test_waiting_and_cancel_reasons_are_needed_unless_the_tenant_says_not(
    app, tenant, kit
):
    ports, *_ = kit
    with tenant_session(app, tenant) as db:
        t = _open(db, tenant, ports)
        with pytest.raises(BadRequestError):
            actions.move_ticket(
                db, scope=_scope(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id,
                expected_version=1, target=Status.PENDING, ports=ports,
            )  # fmt: skip
        with pytest.raises(BadRequestError):
            actions.move_ticket(
                db, scope=_scope(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id,
                expected_version=1, target=Status.CANCELLED, ports=ports,
            )  # fmt: skip
        tenant_settings.save_settings(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all,
            settings=TicketSettings(waiting_reason_required=False, cancel_reason_required=False),
            expected_version=1,
        )  # fmt: skip
        ok = actions.move_ticket(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=1, target=Status.PENDING, ports=ports,
        )  # fmt: skip
        assert ok.status == "pending"
        db.rollback()


# ── settings ────────────────────────────────────────────────────────────────


def test_settings_are_the_defaults_until_saved_then_versioned(app, tenant):
    with tenant_session(app, tenant) as db:
        assert (
            tenant_settings.read_settings(db, scope=_scope(tenant)) == TicketSettings()
        )
        first = tenant_settings.ensure_defaults(db, scope=_scope(tenant))
        assert first == TicketSettings()
        again = tenant_settings.ensure_defaults(db, scope=_scope(tenant))
        assert again.version == 1
        from dataclasses import replace

        saved = tenant_settings.save_settings(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all, expected_version=1,
            settings=replace(first, bulk_limit=50, duplicate_warn=40),
        )  # fmt: skip
        assert (saved.bulk_limit, saved.duplicate_warn, saved.version) == (50, 40, 2)
        with pytest.raises(ConflictError):  # stale
            tenant_settings.save_settings(
                db, scope=_scope(tenant), actor=STAFF, holds=holds_all, expected_version=1,
                settings=first,
            )  # fmt: skip
        with pytest.raises(BadRequestError):  # warn above likely
            tenant_settings.save_settings(
                db, scope=_scope(tenant), actor=STAFF, holds=holds_all, expected_version=2,
                settings=replace(first, duplicate_warn=90, duplicate_likely=80),
            )  # fmt: skip
        with pytest.raises(ForbiddenError):
            tenant_settings.save_settings(
                db, scope=_scope(tenant), actor=STAFF, holds=holds_none, expected_version=2,
                settings=first,
            )  # fmt: skip
        db.rollback()


def test_the_weights_round_trip(app, tenant):
    from dataclasses import replace

    from dotmac_ticketing.contracts import DuplicateWeights

    weights = DuplicateWeights(title_exact=30, links=(("site", 12), ("account", 5)))
    with tenant_session(app, tenant) as db:
        base = tenant_settings.ensure_defaults(db, scope=_scope(tenant))
        tenant_settings.save_settings(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all, expected_version=1,
            settings=replace(base, duplicate_weights=weights),
        )  # fmt: skip
        db.flush()
        db.expire_all()
        got = tenant_settings.read_settings(db, scope=_scope(tenant)).duplicate_weights
        assert got == weights
        db.rollback()


def test_settings_of_one_tenant_never_reach_another(app, admin, tenant):
    from dotmac_ticketing.contracts import TicketSettings as TS
    from ticketing_support import add_tenant

    other = add_tenant(admin, "t1other")
    with tenant_session(app, tenant) as db:
        tenant_settings.ensure_defaults(db, scope=_scope(tenant))
        tenant_settings.save_settings(
            db, scope=_scope(tenant), actor=STAFF, holds=holds_all, expected_version=1,
            settings=TS(bulk_limit=7),
        )  # fmt: skip
        db.commit()
    with tenant_session(app, other) as db:
        assert tenant_settings.read_settings(db, scope=_scope(other)).bulk_limit == 100
        db.rollback()
    assert OTHER  # (imported fixture value is used elsewhere)
