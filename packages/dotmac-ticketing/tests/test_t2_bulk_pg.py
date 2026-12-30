# ruff: noqa: E501, F811, C408  (long lines kept whole by `# fmt: skip`; fixtures imported)
"""T2: bulk change, previewed first."""

from __future__ import annotations

import uuid

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, ForbiddenError
from dotmac_ticketing import actions, bulk, relations, service
from dotmac_ticketing.contracts import BulkChange, CreateTicket, TicketEdit
from dotmac_ticketing.lifecycle import Priority, Status
from test_core_ports_pg import (  # noqa: F401  (fixtures and helpers)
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


def opn(db, tenant, ports, **fields):
    return actions.open_ticket(
        db, scope=S(tenant), actor=STAFF, holds=holds_all,
        command=CreateTicket(**{"title": "t", **fields}), key=uuid.uuid4().hex, ports=ports,
    ).ticket  # fmt: skip


def kw(tenant, ids, change, **extra):
    return dict(scope=S(tenant), actor=STAFF, holds=holds_all, ticket_ids=ids, change=change, **extra)  # fmt: skip


def test_preview_changes_nothing(app, tenant, kit):
    ports, recorder, _, _, observer = kit
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, S(tenant))
        a, b = opn(db, tenant, ports), opn(db, tenant, ports, priority=Priority.HIGH)
        events, told = len(recorder.events), len(observer.changes)
        preview = bulk.preview_bulk(db, **kw(tenant, [a.id, b.id], BulkChange(priority=Priority.HIGH)))  # fmt: skip
        assert [(r.ticket_id, r.changes, r.refused) for r in preview.rows] == [
            (a.id, ("priority",), None), (b.id, (), None),
        ]  # fmt: skip
        assert preview.preview_key
        assert (len(recorder.events), len(observer.changes)) == (events, told)
        assert service.get_ticket(db, scope=S(tenant), ticket_id=a.id).version == 1
        db.rollback()


def test_bulk_applies_only_what_was_previewed(app, tenant, kit):
    ports, recorder, _, _, _ = kit
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, S(tenant))
        a, b, c = (opn(db, tenant, ports) for _ in range(3))
        change = BulkChange(priority=Priority.URGENT)
        ids = [a.id, b.id, c.id]
        preview = bulk.preview_bulk(db, **kw(tenant, ids, change))
        with pytest.raises(BadRequestError, match="preview again"):
            bulk.apply_bulk(db, each=lambda w: w(), preview_key=preview.preview_key, ports=ports, **kw(tenant, ids, BulkChange(priority=Priority.LOW)))  # fmt: skip
        with pytest.raises(BadRequestError, match="preview again"):
            bulk.apply_bulk(db, each=lambda w: w(), preview_key=preview.preview_key, ports=ports, **kw(tenant, ids[:2], change))  # fmt: skip
        actions.edit_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=c.id, expected_version=1, edit=TicketEdit(title="moved"), ports=ports)  # fmt: skip
        with pytest.raises(BadRequestError, match="preview again"):
            bulk.apply_bulk(db, each=lambda w: w(), preview_key=preview.preview_key, ports=ports, **kw(tenant, ids, change))  # fmt: skip
        assert (
            service.get_ticket(db, scope=S(tenant), ticket_id=a.id).priority == "medium"
        )
        again = bulk.preview_bulk(db, **kw(tenant, ids, change))
        result = bulk.apply_bulk(db, each=lambda w: w(), preview_key=again.preview_key, ports=ports, **kw(tenant, ids, change))  # fmt: skip
        assert [(r.done, r.refused, r.version) for r in result.rows] == [(True, None, 2), (True, None, 2), (True, None, 3)]  # fmt: skip
        with pytest.raises(BadRequestError):  # the same picture twice: the key is stale
            bulk.apply_bulk(db, each=lambda w: w(), preview_key=again.preview_key, ports=ports, **kw(tenant, ids, change))  # fmt: skip
        db.rollback()


def test_each_ticket_answers_done_or_skipped_with_why(app, tenant, kit):
    ports, _, _, _, _ = kit
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, S(tenant))
        ok, merged_src, target, resolved = (opn(db, tenant, ports) for _ in range(4))
        relations.merge(db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, ticket_id=merged_src.id, expected_version=1, into_id=target.id, into_version=1, reason=None)  # fmt: skip
        actions.move_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=resolved.id, expected_version=1, target=Status.RESOLVED, ports=ports)  # fmt: skip
        ghost = uuid.uuid4()
        change = BulkChange(status=Status.PENDING)
        ids = [ok.id, merged_src.id, resolved.id, ghost]
        preview = bulk.preview_bulk(db, **kw(tenant, ids, change))
        assert [r.refused for r in preview.rows] == [None, "merged", "transition_not_allowed", "not_found"]  # fmt: skip
        result = bulk.apply_bulk(db, each=lambda w: w(), preview_key=preview.preview_key, ports=ports, **kw(tenant, ids, change))  # fmt: skip
        assert [(r.done, r.refused) for r in result.rows] == [
            (True, None), (False, "merged"), (False, "transition_not_allowed"), (False, "not_found"),
        ]  # fmt: skip
        assert (
            service.get_ticket(db, scope=S(tenant), ticket_id=ok.id).status == "pending"
        )
        same = bulk.preview_bulk(db, **kw(tenant, [ok.id], change))
        out = bulk.apply_bulk(db, each=lambda w: w(), preview_key=same.preview_key, ports=ports, **kw(tenant, [ok.id], change))  # fmt: skip
        assert [(r.done, r.refused) for r in out.rows] == [(False, "no_change")]
        db.rollback()


def test_a_reason_is_asked_for_in_the_preview(app, tenant, kit):
    ports, _, _, _, _ = kit
    with tenant_session(app, tenant) as db:
        a = opn(db, tenant, ports)
        preview = bulk.preview_bulk(db, **kw(tenant, [a.id], BulkChange(status=Status.CANCELLED)))  # fmt: skip
        assert preview.rows[0].refused == "reason_needed"
        db.rollback()


def test_a_failing_ticket_is_rolled_back_by_the_apps_unit_and_the_rest_go_on(
    app, tenant, kit
):
    ports, _, _, people, _ = kit
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, S(tenant))
        a, b = sorted(
            (opn(db, tenant, ports), opn(db, tenant, ports)), key=lambda t: str(t.id)
        )  # worked in id order: the first is a
        change = BulkChange(priority=Priority.URGENT, team_id=TEAM)
        preview = bulk.preview_bulk(db, **kw(tenant, [a.id, b.id], change))
        seen = {"n": 0}
        original = people.can_team_be_assigned

        def flaky(db_, scope, check):
            seen["n"] += 1
            return original(db_, scope, check) and seen["n"] == 1

        people.can_team_be_assigned = flaky  # type: ignore[method-assign]
        units = []

        def each(work):
            nested = db.begin_nested()  # the application's own unit
            try:
                work()
                nested.commit()
                units.append("ok")
            except Exception:
                nested.rollback()
                units.append("rolled back")
                raise

        result = bulk.apply_bulk(db, preview_key=preview.preview_key, ports=ports, each=each, **kw(tenant, [a.id, b.id], change))  # fmt: skip
        assert units == ["ok", "rolled back"]
        assert [(r.done, bool(r.refused)) for r in result.rows] == [
            (True, False),
            (False, True),
        ]
        second = service.get_ticket(db, scope=S(tenant), ticket_id=b.id)
        db.refresh(second)
        assert (second.priority, second.version, second.assigned_team_id) == ("medium", 1, None)  # fmt: skip
        db.rollback()


def test_limit_and_rights(app, tenant, kit):
    ports, _, _, _, _ = kit
    with tenant_session(app, tenant) as db:
        a = opn(db, tenant, ports)
        change = BulkChange(priority=Priority.LOW)
        with pytest.raises(BadRequestError, match="at most 100"):
            bulk.preview_bulk(
                db, **kw(tenant, [uuid.uuid4() for _ in range(101)], change)
            )
        with pytest.raises(BadRequestError):
            bulk.preview_bulk(db, **kw(tenant, [], change))
        with pytest.raises(ForbiddenError):
            bulk.preview_bulk(db, **{**kw(tenant, [a.id], change), "holds": holds_none})
        only_work = lambda p: p == "ticketing.work"  # noqa: E731
        with pytest.raises(ForbiddenError):
            bulk.preview_bulk(db, **{**kw(tenant, [a.id], BulkChange(assignee_id=OTHER)), "holds": only_work})  # fmt: skip
        bulk.preview_bulk(db, **{**kw(tenant, [a.id], change), "holds": only_work})
        db.rollback()
