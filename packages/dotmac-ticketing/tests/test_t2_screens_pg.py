# ruff: noqa: E501, F811, C408
"""What the screens need: same requester, statuses and channel in use, short
reason labels, and one reason for a bulk batch."""

from __future__ import annotations

import dataclasses
import uuid

import pytest
from dotmac_kernel.exceptions import BadRequestError
from dotmac_ticketing import actions, bulk, reasons, relations
from dotmac_ticketing import settings as tsettings
from dotmac_ticketing.contracts import BulkChange
from dotmac_ticketing.lifecycle import Channel, Status
from test_core_ports_pg import (  # noqa: F401
    STAFF,
    admin,
    app,
    database,
    holds_all,
    kit,
    tenant,
)
from test_t2_review2_pg import S, fresh, opn
from ticketing_support import tenant_session


def save(db, tenant, **changes):
    now = tsettings.ensure_defaults(db, scope=S(tenant))
    return tsettings.save_settings(
        db, scope=S(tenant), actor=STAFF, holds=holds_all,
        settings=dataclasses.replace(now, **changes), expected_version=now.version,
    )  # fmt: skip


def move(db, tenant, ports, t, target, reason=None):
    return actions.move_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, expected_version=fresh(db, tenant, t).version, target=target, reason=reason, ports=ports)  # fmt: skip


# 1 ──────────────────────────────────────────────────────────────────────────
def test_same_requester_is_a_public_question(app, tenant, kit):
    ports = kit[0]
    one = uuid.uuid4()
    with tenant_session(app, tenant) as db:
        a = opn(db, tenant, ports, requested_by_id=one, requester_kind="customer")
        b = opn(db, tenant, ports, requested_by_id=one, requester_kind="customer", requester_email="a@example.org")  # fmt: skip
        c = opn(db, tenant, ports, requested_by_id=uuid.uuid4(), requester_kind="customer")  # fmt: skip
        ask = lambda x, y: relations.same_requester(
            db, scope=S(tenant), ticket_id=x.id, other_id=y.id
        )  # noqa: E731
        assert ask(a, b) is True and ask(a, c) is False
        assert ask(opn(db, tenant, ports), opn(db, tenant, ports)) is True
        db.rollback()


# 2 ──────────────────────────────────────────────────────────────────────────
def test_today_nothing_is_switched_off_and_there_is_no_default_channel(app, tenant):
    with tenant_session(app, tenant) as db:
        now = tsettings.read_settings(db, scope=S(tenant))
        assert (now.disabled_statuses, now.default_channel, now.reason_labels) == ((), None, ())  # fmt: skip
        db.rollback()


def test_a_switched_off_status_cannot_be_chosen_but_its_tickets_move_out(
    app, tenant, kit
):
    ports = kit[0]
    with tenant_session(app, tenant) as db:
        save(db, tenant, waiting_reason_required=False)
        t = opn(db, tenant, ports)
        t = move(db, tenant, ports, t, Status.ON_HOLD)
        save(db, tenant, waiting_reason_required=False, disabled_statuses=("on_hold", "pending"))  # fmt: skip
        other = opn(db, tenant, ports)
        with pytest.raises(BadRequestError, match="not in use"):
            move(db, tenant, ports, other, Status.PENDING)
        assert tsettings.statuses_in_use(db, scope=S(tenant)) == tuple(s for s in Status if s.value not in ("on_hold", "pending"))  # fmt: skip
        t = move(db, tenant, ports, t, Status.OPEN)  # out of it is allowed
        assert t.status == "open"
        db.rollback()


def test_the_statuses_the_module_needs_cannot_be_switched_off(app, tenant):
    with tenant_session(app, tenant) as db:
        for needed in ("new", "open", "resolved", "closed", "cancelled", "merged"):
            with pytest.raises(BadRequestError, match="needs"):
                save(db, tenant, disabled_statuses=(needed,))
        with pytest.raises(BadRequestError, match="unknown status"):
            save(db, tenant, disabled_statuses=("nonsense",))
        db.rollback()


def test_the_default_channel_fills_a_ticket_opened_without_one(app, tenant, kit):
    ports = kit[0]
    with tenant_session(app, tenant) as db:
        before = opn(db, tenant, ports)
        assert before.channel is None
        with pytest.raises(BadRequestError, match="channel"):
            save(db, tenant, default_channel="smoke")
        save(db, tenant, default_channel="web")
        assert opn(db, tenant, ports).channel == "web"
        assert opn(db, tenant, ports, channel=Channel.PHONE).channel == "phone"
        db.rollback()


# 3 ──────────────────────────────────────────────────────────────────────────
def test_declared_reasons_have_short_labels_renamable_per_tenant(app, tenant):
    with tenant_session(app, tenant) as db:
        labels = reasons.reason_labels(db, scope=S(tenant))
        assert labels["awaiting_third_party"] == "Awaiting third party"
        assert all(0 < len(v) <= 40 for v in labels.values())
        save(db, tenant, reason_labels=(("awaiting_third_party", "Supplier delay"),))
        assert reasons.reason_labels(db, scope=S(tenant))["awaiting_third_party"] == "Supplier delay"  # fmt: skip
        with pytest.raises(BadRequestError, match="reason"):
            save(db, tenant, reason_labels=(("nope_not_declared", "x"),))
        with pytest.raises(BadRequestError, match="label"):
            save(db, tenant, reason_labels=(("duplicate", "x" * 61),))
        db.rollback()


# 4 ──────────────────────────────────────────────────────────────────────────
def test_bulk_one_reason_is_checked_per_ticket(app, tenant, kit):
    ports = kit[0]
    with tenant_session(app, tenant) as db:
        a, b, c = (opn(db, tenant, ports) for _ in range(3))
        save(db, tenant, waiting_reason_required=True)
        b = move(db, tenant, ports, b, Status.ON_HOLD, "awaiting_third_party")
        c = move(db, tenant, ports, c, Status.RESOLVED)
        good = BulkChange(status=Status.ON_HOLD, reason="awaiting_third_party")
        kw = dict(scope=S(tenant), actor=STAFF, holds=holds_all, ticket_ids=[a.id, b.id, c.id])  # fmt: skip
        rows = {r.ticket_id: r for r in bulk.preview_bulk(db, change=good, **kw).rows}
        assert rows[a.id].changes == ("status",)
        assert (
            rows[b.id].changes == () and rows[b.id].refused is None
        )  # same status, same reason
        assert rows[c.id].refused is not None  # resolved -> on_hold not allowed
        bad = BulkChange(status=Status.ON_HOLD, reason="awaiting_customer_reply")
        assert {r.refused for r in bulk.preview_bulk(db, change=bad, **kw).rows if r.ticket_id == a.id} == {"bad_reason"}  # fmt: skip
        again = BulkChange(status=Status.ON_HOLD, reason="automation")
        rows = {r.ticket_id: r for r in bulk.preview_bulk(db, change=again, **kw).rows}
        assert rows[b.id].changes == (
            "status",
        )  # a new reason on the same status is a change
        with pytest.raises(BadRequestError, match="needs a status"):
            bulk.preview_bulk(db, change=BulkChange(reason="automation"), **kw)
        db.rollback()
