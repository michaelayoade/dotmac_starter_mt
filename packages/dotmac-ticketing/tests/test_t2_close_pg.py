# ruff: noqa: E501, F811  (long lines kept whole by `# fmt: skip`; fixtures imported)
"""T2, first part: the ticket's own close count, and reopen."""

from __future__ import annotations

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError
from dotmac_ticketing import actions, service
from dotmac_ticketing.contracts import (
    TicketActor,
)
from dotmac_ticketing.lifecycle import Status
from test_core_ports_pg import (  # noqa: F401  (fixtures and helpers)
    OTHER,
    STAFF,
    _no_reason_needed,
    _open,
    _reasons,
    admin,
    app,
    database,
    holds_all,
    kit,
    tenant,
)
from ticketing_support import tenant_session


def _scope(tenant):
    return TenantScope(tenant)


def _to(db, tenant, ports, ticket, status, **kw):
    return actions.move_ticket(
        db, scope=_scope(tenant), actor=STAFF, holds=holds_all, ticket_id=ticket.id,
        expected_version=ticket.version, target=Status(status), ports=ports, **kw,
    )  # fmt: skip


def _close(db, tenant, ports, ticket):
    return _to(db, tenant, ports, _to(db, tenant, ports, ticket, "resolved"), "closed")


def test_the_round_counts_each_finish_once_and_a_confirmation_is_the_same_round(
    app, tenant, kit
):
    ports, _, _, _, observer = kit
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, _scope(tenant))
        t = _open(db, _scope(tenant), ports)
        t = _to(db, tenant, ports, t, "open")
        assert t.close_count == 0
        t = _to(db, tenant, ports, t, "resolved")
        assert t.close_count == 1 and observer.changes[-1].close_count == 1
        t = _to(db, tenant, ports, t, "closed")  # the confirmation: same round
        assert t.close_count == 1
        t = _to(db, tenant, ports, t, "open")  # reopened
        told = observer.changes[-1]
        assert told.reopened and told.close_count == 1
        assert t.resolved_at is None and t.closed_at is None
        t = _close(db, tenant, ports, t)  # a second finish: round 2
        assert t.close_count == 2
        t = _to(db, tenant, ports, t, "open")
        assert t.close_count == 2
        # cancelling is not finishing
        t = _to(db, tenant, ports, t, "cancelled", reason="duplicate")
        assert t.close_count == 2
        # the history keeps every line
        statuses = [
            c.new_value
            for c in service.list_ticket_changes(db, scope=_scope(tenant), ticket_id=t.id)
            if c.field == "status"
        ]  # fmt: skip
        assert statuses[:5] == ["new", "open", "resolved", "closed", "open"]
        db.rollback()


def test_a_system_or_rule_move_to_waiting_or_cancelled_needs_a_declared_reason(
    app, tenant, kit
):
    ports, *_ = kit
    rule = TicketActor("rule", ref="stale-sweep")
    system = TicketActor("system", ref="timer")
    with tenant_session(app, tenant) as db:
        for actor in (rule, system):
            t = _open(db, _scope(tenant), ports, actor=actor)
            for target in ("pending", "on_hold", "cancelled"):
                with pytest.raises(BadRequestError):  # no silent pass
                    actions.move_ticket(
                        db, scope=_scope(tenant), actor=actor, holds=lambda _: False,
                        ticket_id=t.id, expected_version=t.version,
                        target=Status(target), ports=ports,
                    )  # fmt: skip
            moved = actions.move_ticket(  # the starting reason "automation" is declared
                db, scope=_scope(tenant), actor=actor, holds=lambda _: False,
                ticket_id=t.id, expected_version=t.version, target=Status.PENDING,
                reason="automation", ports=ports,
            )  # fmt: skip
            assert moved.status_reason == "automation"
            gone = actions.move_ticket(
                db, scope=_scope(tenant), actor=actor, holds=lambda _: False,
                ticket_id=t.id, expected_version=moved.version, target=Status.CANCELLED,
                reason="automation", ports=ports,
            )  # fmt: skip
            assert gone.status == "cancelled"
        db.rollback()
    assert OTHER
