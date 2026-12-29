# ruff: noqa: F811, F401, E501, C408, S105, S106, B023
"""Asking the customer to confirm a fix: every state against every event."""

from __future__ import annotations

from sqlalchemy.exc import DBAPIError
import threading
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import ForbiddenError, NotFoundError
from dotmac_ticketing import actions, confirmation, imports
from dotmac_ticketing import settings as tsettings
from dotmac_ticketing.confirmation import ConfirmationRefused
from dotmac_ticketing.contracts import (
    NO_GUARD,
    CreateTicket,
    ImportConfirmation,
    ImportTicket,
    RequesterProof,
    StaleTicketVersion,
    TicketActor,
)
from dotmac_ticketing.lifecycle import Priority, Status
from dotmac_ticketing.models import TenantTicket, TicketConfirmation
from dotmac_ticketing.ports import TicketingPorts, install_ticketing_ports
from sqlalchemy import select
from test_conversation_pg import (
    REQUESTER as CUSTOMER,
)
from test_conversation_pg import (
    STAFF,
    People,
    Recorder,
    admin,
    app,
    database,
    holds_all,
    holds_none,
    tenant,
)
from ticketing_support import tenant_session


class Observer:
    def __init__(self) -> None:
        self.changes: list = []

    def changed(self, db, scope, change):  # type: ignore[no-untyped-def]
        self.changes.append(change)


class Wake:
    def __init__(self) -> None:
        self.calls: list = []

    def wake_at(self, db, scope, purpose, at):  # type: ignore[no-untyped-def]
        self.calls.append((purpose, at))


@pytest.fixture
def kit():
    recorder, observer, wake = Recorder(), Observer(), Wake()
    counter = iter(range(1, 10_000))
    ports = TicketingPorts(
        people=People(),
        recorder=recorder,
        guard=NO_GUARD,
        observers=(observer,),
        wake=wake,
        next_number=lambda *_: f"K-{next(counter)}-{uuid.uuid4().hex[:5]}",
    )
    install_ticketing_ports(ports)
    return ports, recorder, observer, wake


def _setup(db, scope, **changes):
    tsettings.ensure_defaults(db, scope=scope)
    tsettings.save_settings(
        db,
        scope=scope,
        actor=STAFF,
        holds=holds_all,
        settings=replace(
            tsettings.read_settings(db, scope=scope),
            confirmation_enabled=True,
            confirmation_hours=1,
            **changes,
        ),
        expected_version=1,
    )


def _resolved(db, scope, ports):
    t = actions.open_ticket(
        db,
        scope=scope,
        actor=STAFF,
        holds=holds_all,
        command=CreateTicket(title="t", priority=Priority.LOW),
        key=uuid.uuid4().hex,
        ports=ports,
    ).ticket
    return actions.move_ticket(
        db,
        scope=scope,
        actor=STAFF,
        holds=holds_all,
        ticket_id=t.id,
        expected_version=t.version,
        target=Status.RESOLVED,
        ports=ports,
    )


def _ticket(db, scope, ticket_id):
    return db.scalar(
        select(TenantTicket)
        .where(TenantTicket.id == ticket_id)
        .execution_options(populate_existing=True)
    )


def _ask(db, scope, ports, t):
    return confirmation.ask_confirmation(
        db,
        scope=scope,
        actor=STAFF,
        holds=holds_all,
        ticket_id=t.id,
        expected_version=_ticket(db, scope, t.id).version,
        key=uuid.uuid4().hex,
        ports=ports,
    )


def _customer(db, scope, ports, t, fn, **kw):
    return fn(
        db,
        scope=scope,
        actor=CUSTOMER,
        holds=holds_none,
        ticket_id=t.id,
        expected_version=_ticket(db, scope, t.id).version,
        via="customer",
        proof=RequesterProof(t.id, CUSTOMER),
        ports=ports,
        **kw,
    )


LATE = datetime.now(UTC) + timedelta(days=3)

STATES = ["none", "asked", "confirmed", "disputed", "auto_confirmed", "withdrawn"]
EVENTS = ["confirm", "dispute", "wait_over", "withdraw"]
#: (state, event) -> the state afterwards, or "refused", or None (nothing
#: happens: no round, or nothing waiting)
TABLE = {
    ("none", "confirm"): "refused",
    ("none", "dispute"): "refused",
    ("none", "wait_over"): None,
    ("none", "withdraw"): None,
    ("asked", "confirm"): "confirmed",
    ("asked", "dispute"): "disputed",
    ("asked", "wait_over"): "auto_confirmed",
    ("asked", "withdraw"): "withdrawn",
    ("confirmed", "confirm"): "confirmed",
    ("confirmed", "dispute"): "refused",
    ("confirmed", "wait_over"): "confirmed",
    ("confirmed", "withdraw"): None,
    ("disputed", "confirm"): "refused",
    ("disputed", "dispute"): "disputed",
    ("disputed", "wait_over"): "disputed",
    ("disputed", "withdraw"): None,
    ("auto_confirmed", "confirm"): "auto_confirmed",
    ("auto_confirmed", "dispute"): "refused",
    ("auto_confirmed", "wait_over"): "auto_confirmed",
    ("auto_confirmed", "withdraw"): None,
    ("withdrawn", "confirm"): "refused",
    ("withdrawn", "dispute"): "refused",
    ("withdrawn", "wait_over"): "withdrawn",
    ("withdrawn", "withdraw"): None,
}
#: where the ticket stands after each answer
TICKET_AFTER = {
    "confirmed": "closed",
    "auto_confirmed": "closed",
    "disputed": "open",
}


def _into(db, scope, ports, state):
    t = _resolved(db, scope, ports)
    if state == "none":
        return t
    _ask(db, scope, ports, t)
    if state == "confirmed":
        _customer(db, scope, ports, t, confirmation.confirm)
    elif state == "disputed":
        _customer(db, scope, ports, t, confirmation.dispute, note="no")
    elif state == "auto_confirmed":
        confirmation.settle_ticket(
            db, scope=scope, ticket_id=t.id, now=LATE, ports=ports
        )
    elif state == "withdrawn":
        confirmation.withdraw_confirmation(
            db,
            scope=scope,
            actor=STAFF,
            holds=holds_all,
            ticket_id=t.id,
            expected_version=_ticket(db, scope, t.id).version,
            ports=ports,
        )
    return t


def _event(db, scope, ports, t, event):
    if event == "confirm":
        return _customer(db, scope, ports, t, confirmation.confirm)
    if event == "dispute":
        return _customer(db, scope, ports, t, confirmation.dispute, note="still bad")
    if event == "wait_over":
        return confirmation.settle_ticket(
            db, scope=scope, ticket_id=t.id, now=LATE, ports=ports
        )
    return confirmation.withdraw_confirmation(
        db,
        scope=scope,
        actor=STAFF,
        holds=holds_all,
        ticket_id=t.id,
        expected_version=_ticket(db, scope, t.id).version,
        ports=ports,
    )


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("event", EVENTS)
def test_state_table_pair_by_pair(app, tenant, kit, state, event) -> None:
    ports = kit[0]
    scope = TenantScope(tenant)
    expected = TABLE[(state, event)]
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        t = _into(db, scope, ports, state)
        version_before = _ticket(db, scope, t.id).version
        status_before = _ticket(db, scope, t.id).status
        if expected == "refused":
            with pytest.raises(ConfirmationRefused):
                _event(db, scope, ports, t, event)
            assert _ticket(db, scope, t.id).version == version_before
            return
        got = _event(db, scope, ports, t, event)
        if expected is None:
            assert got is None or got.state == state
            assert _ticket(db, scope, t.id).version == version_before
            return
        assert got.state == expected
        after = _ticket(db, scope, t.id)
        if expected == state:  # the same answer again: nothing moves
            assert (after.version, after.status) == (version_before, status_before)
        elif expected in TICKET_AFTER:
            assert after.status == TICKET_AFTER[expected]
            assert after.version > version_before
        else:  # withdrawn: the ticket itself is untouched
            assert after.status == "resolved"
        db.rollback()


def test_the_table_is_complete() -> None:
    assert set(TABLE) == {(s, e) for s in STATES for e in EVENTS}


def test_ask_gives_the_token_once_and_a_retry_gives_none(app, tenant, kit) -> None:
    ports = kit[0]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        t = _resolved(db, scope, ports)
        key = uuid.uuid4().hex
        args = dict(
            scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=t.version, key=key, ports=ports,
        )  # fmt: skip
        first = confirmation.ask_confirmation(db, **args)
        again = confirmation.ask_confirmation(db, **args)
        assert first.token and first.state == "asked" and first.round == 1
        assert again.token is None and again.round == 1
        row = db.scalar(select(TicketConfirmation))
        assert row.token_digest != first.token and len(row.token_digest) == 64
        db.rollback()


def test_ask_is_refused_when_off_unresolved_waiting_or_by_a_requester(
    app, tenant, kit
) -> None:
    ports = kit[0]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        t = _resolved(db, scope, ports)
        with pytest.raises(ConfirmationRefused):  # off by default
            _ask(db, scope, ports, t)
        _setup(db, scope)
        open_one = actions.open_ticket(
            db, scope=scope, actor=STAFF, holds=holds_all,
            command=CreateTicket(title="x"), key=uuid.uuid4().hex, ports=ports,
        ).ticket  # fmt: skip
        with pytest.raises(ConfirmationRefused):
            _ask(db, scope, ports, open_one)
        _ask(db, scope, ports, t)
        with pytest.raises(ConfirmationRefused):  # one waiting at a time
            _ask(db, scope, ports, t)
        with pytest.raises(ForbiddenError):
            confirmation.ask_confirmation(
                db, scope=scope, actor=CUSTOMER, holds=holds_none, ticket_id=t.id,
                expected_version=1, key=uuid.uuid4().hex, ports=ports,
            )  # fmt: skip
        db.rollback()


def test_link_opens_confirms_and_a_second_use_changes_nothing(app, tenant, kit) -> None:
    ports = kit[0]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        t = _resolved(db, scope, ports)
        token = _ask(db, scope, ports, t).token
        seen = confirmation.open_link(db, scope=scope, token=token)
        assert seen.ticket_id == t.id and seen.state == "asked"
        opened = db.scalar(select(TicketConfirmation.token_opened_at))
        assert opened is not None
        link = dict(
            scope=scope, actor=TicketActor("system", ref="portal"), holds=holds_none,
            ticket_id=t.id, expected_version=0, via="link", proof=token, ports=ports,
        )  # fmt: skip
        done = confirmation.confirm(db, **link)
        assert done.state == "confirmed" and done.settled_via == "link"
        version = _ticket(db, scope, t.id).version
        again = confirmation.confirm(db, **link)
        assert again.state == "confirmed"
        assert _ticket(db, scope, t.id).version == version  # nothing moved
        assert confirmation.open_link(db, scope=scope, token=token).state == "confirmed"
        assert db.scalar(select(TicketConfirmation.token_opened_at)) == opened
        with pytest.raises(ForbiddenError):  # a wrong token proves nothing
            confirmation.confirm(db, **{**link, "proof": "nope"})
        with pytest.raises(NotFoundError):
            confirmation.open_link(db, scope=scope, token="nope")
        db.rollback()


def test_an_expired_link_is_refused_while_the_question_waits(app, tenant, kit) -> None:
    ports = kit[0]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        t = _resolved(db, scope, ports)
        token = _ask(db, scope, ports, t).token
        with pytest.raises(ConfirmationRefused):
            confirmation.open_link(db, scope=scope, token=token, now=LATE)
        with pytest.raises(ConfirmationRefused):
            confirmation.confirm(
                db, scope=scope, actor=TicketActor("system", ref="p"), holds=holds_none,
                ticket_id=t.id, expected_version=0, via="link", proof=token, ports=ports,
                now=LATE,
            )  # fmt: skip
        db.rollback()


def test_an_imported_digest_still_opens_and_answers(app, tenant, kit) -> None:
    ports = kit[0]
    scope = TenantScope(tenant)
    import hashlib

    token = "link-sent-before-the-switch"
    when = datetime(2026, 12, 1, tzinfo=UTC)
    with tenant_session(app, tenant) as db:
        tid = imports.import_ticket(
            db,
            scope=scope,
            record=ImportTicket(
                id=uuid.uuid4(), number="OLD-1", title="x", status=Status.RESOLVED,
                priority=Priority.LOW, created_at=when, updated_at=when, resolved_at=when,
            ),
        )  # fmt: skip
        imports.import_confirmation(
            db,
            scope=scope,
            record=ImportConfirmation(
                tid, 1, "asked", when, token_digest=hashlib.sha256(token.encode()).hexdigest(),
                token_expires_at=datetime.now(UTC) + timedelta(days=1),
                due_at=datetime.now(UTC) + timedelta(days=1),
            ),
        )  # fmt: skip
        assert confirmation.open_link(db, scope=scope, token=token).ticket_id == tid
        done = confirmation.confirm(
            db, scope=scope, actor=TicketActor("system", ref="p"), holds=holds_none,
            ticket_id=tid, expected_version=0, via="link", proof=token, ports=ports,
        )  # fmt: skip
        assert done.state == "confirmed" and _ticket(db, scope, tid).status == "closed"
        db.rollback()


def test_staff_move_withdraws_a_waiting_question(app, tenant, kit) -> None:
    ports = kit[0]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        for how in ("reopen", "close"):
            t = _resolved(db, scope, ports)
            _ask(db, scope, ports, t)
            version = _ticket(db, scope, t.id).version
            if how == "reopen":
                actions.move_ticket(
                    db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
                    expected_version=version, target=Status.OPEN, ports=ports,
                )  # fmt: skip
            else:
                actions.move_ticket(
                    db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
                    expected_version=version, target=Status.CLOSED, ports=ports,
                )  # fmt: skip
            row = db.scalar(
                select(TicketConfirmation)
                .where(TicketConfirmation.ticket_id == t.id)
                .execution_options(populate_existing=True)
            )
            assert row.state == "withdrawn" and row.settled_via == "staff"
        db.rollback()


def test_the_wait_over_respects_auto_confirm_and_a_bad_ticket_does_not_stop_the_rest(
    app, tenant, kit
) -> None:
    ports = kit[0]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope, auto_confirm=False)
        t = _resolved(db, scope, ports)
        _ask(db, scope, ports, t)
        assert (
            confirmation.settle_due(db, scope=scope, now=LATE, ports=ports).settled == 0
        )
        assert _ticket(db, scope, t.id).status == "resolved"
        row = db.scalar(select(TicketConfirmation))
        assert row.state == "asked"
        _setup_auto = tsettings.read_settings(db, scope=scope)
        tsettings.save_settings(
            db, scope=scope, actor=STAFF, holds=holds_all,
            settings=replace(_setup_auto, auto_confirm=True),
            expected_version=_setup_auto.version,
        )  # fmt: skip
        assert confirmation.due_tickets(db, scope=scope, now=LATE) == [t.id]
        assert (
            confirmation.settle_due(db, scope=scope, now=LATE, ports=ports).settled == 1
        )
        assert (
            confirmation.settle_due(db, scope=scope, now=LATE, ports=ports).settled == 0
        )
        assert _ticket(db, scope, t.id).status == "closed"
        db.rollback()


def test_observers_events_and_wake_are_told(app, tenant, kit) -> None:
    ports, recorder, observer, wake = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        t = _resolved(db, scope, ports)
        asked = _ask(db, scope, ports, t)
        assert observer.changes[-1].command == "confirmation"
        assert observer.changes[-1].confirmation.after == "asked"
        assert wake.calls[-1] == ("confirmations", asked.due_at)
        _customer(db, scope, ports, t, confirmation.confirm)
        last = observer.changes[-1]
        assert (last.confirmation.before, last.confirmation.after) == (
            "asked",
            "confirmed",
        )
        assert last.status.after == "closed"  # one call carries both
        types = [e.event_type for e in recorder.events]
        assert "ticketing.ticket.confirmation_asked" in types
        assert "ticketing.ticket.confirmation_settled" in types
        payloads = [str(e.payload) for e in recorder.events]
        assert not any("still bad" in p for p in payloads)
        assert wake.calls[-1] == ("confirmations", None)
        db.rollback()


def test_a_dispute_note_is_kept_but_never_told(app, tenant, kit) -> None:
    ports, recorder, _observer, _ = kit
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        t = _resolved(db, scope, ports)
        _ask(db, scope, ports, t)
        view = _customer(
            db, scope, ports, t, confirmation.dispute, note="  not fixed  "
        )
        assert view.note is None  # the note is staff's to read, never the answerer's
        assert db.scalar(select(TicketConfirmation.note)) == "not fixed"
        assert _ticket(db, scope, t.id).status == "open"
        assert all("not fixed" not in str(e.payload) for e in recorder.events)
        assert all("not fixed" not in str(a.details) for a in recorder.audits)
        db.rollback()


def test_a_stale_version_and_an_unproven_customer_are_refused(app, tenant, kit) -> None:
    ports = kit[0]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        t = _resolved(db, scope, ports)
        _ask(db, scope, ports, t)
        with pytest.raises(StaleTicketVersion):
            confirmation.confirm(
                db, scope=scope, actor=CUSTOMER, holds=holds_none, ticket_id=t.id,
                expected_version=1, via="customer",
                proof=RequesterProof(t.id, CUSTOMER), ports=ports,
            )  # fmt: skip
        with pytest.raises(ForbiddenError):
            confirmation.confirm(
                db, scope=scope, actor=CUSTOMER, holds=holds_none, ticket_id=t.id,
                expected_version=_ticket(db, scope, t.id).version, via="customer",
                proof=None, ports=ports,
            )  # fmt: skip
        db.rollback()


def test_two_answers_at_once_one_wins(app, tenant, kit) -> None:
    ports = kit[0]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        t = _resolved(db, scope, ports)
        _ask(db, scope, ports, t)
        db.commit()
    first_holds = threading.Event()
    out: dict[str, str] = {}

    def confirm_it() -> None:
        with tenant_session(app, tenant) as db:
            _customer(db, scope, ports, t, confirmation.confirm)
            first_holds.set()
            threading.Event().wait(0.8)  # holds the round's row lock
            db.commit()
            out["confirm"] = "saved"

    def dispute_it() -> None:
        first_holds.wait(10)
        with tenant_session(app, tenant) as db:
            try:
                _customer(db, scope, ports, t, confirmation.dispute, note="no")
                db.commit()
                out["dispute"] = "saved"
            except ConfirmationRefused:
                db.rollback()
                out["dispute"] = "refused"
            except StaleTicketVersion:
                db.rollback()
                out["dispute"] = "refused"

    threads = [threading.Thread(target=f) for f in (confirm_it, dispute_it)]
    [x.start() for x in threads]
    [x.join(30) for x in threads]
    assert out == {"confirm": "saved", "dispute": "refused"}
    with tenant_session(app, tenant) as db:
        assert _ticket(db, scope, t.id).status == "closed"
        db.rollback()


def test_a_late_opening_shows_the_settled_round_and_writes_nothing(app, tenant, kit):
    ports = kit[0]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        t = _resolved(db, scope, ports)
        token = _ask(db, scope, ports, t).token
        confirmation.settle_ticket(
            db, scope=scope, ticket_id=t.id, now=LATE, ports=ports
        )
        seen = confirmation.open_link(db, scope=scope, token=token, now=LATE)
        assert seen.state == "auto_confirmed"
        assert db.scalar(select(TicketConfirmation.token_opened_at)) is None
        db.rollback()


def test_staff_note_never_reaches_the_customer_or_the_link(app, tenant, kit):
    ports = kit[0]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        t = _resolved(db, scope, ports)
        token = _ask(db, scope, ports, t).token
        staff_view = confirmation.dispute(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=_ticket(db, scope, t.id).version, via="staff",
            proof=None, note="INTERNAL third time", ports=ports,
        )  # fmt: skip
        assert staff_view.note == "INTERNAL third time"
        late = datetime.now(UTC) + timedelta(days=10)
        views = [
            confirmation.open_link(db, scope=scope, token=token, now=late),
            confirmation.dispute(
                db, scope=scope, actor=TicketActor("system", ref="p"), holds=holds_none,
                ticket_id=t.id, expected_version=0, via="link", proof=token,
                note="x", ports=ports,
            ),  # the same answer again
            _customer(db, scope, ports, t, confirmation.dispute, note="y"),
        ]  # fmt: skip
        assert all(v.note is None and v.state == "disputed" for v in views)
        db.rollback()


class _Hold:
    def __init__(self) -> None:
        self.closed = True

    def may_move(self, db, scope, request):
        from dotmac_ticketing.contracts import MoveVerdict

        if request.target is Status.CLOSED and self.closed:
            return MoveVerdict(False, "work order still open")
        return MoveVerdict(True, None)


def test_the_closing_guard_holds_back_the_customer_and_the_timer(app, tenant, kit):
    ports = replace(kit[0], guard=_Hold())
    install_ticketing_ports(ports)
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        t = _resolved(db, scope, ports)
        _ask(db, scope, ports, t)
        with pytest.raises(confirmation.ConfirmationBlocked) as refused:
            _customer(db, scope, ports, t, confirmation.confirm)
        assert "work order" not in str(refused.value)  # a neutral answer
        run = confirmation.settle_due(db, scope=scope, now=LATE, ports=ports)
        assert (run.settled, run.blocked, run.failed) == (0, 1, 0)
        assert db.scalar(select(TicketConfirmation.state)) == "asked"
        assert _ticket(db, scope, t.id).status == "resolved"
        ports.guard.closed = False  # the guard lets it go: the next run closes it
        run = confirmation.settle_due(db, scope=scope, now=LATE, ports=ports)
        assert run.settled == 1 and _ticket(db, scope, t.id).status == "closed"
        db.rollback()


def test_a_bad_round_does_not_block_the_good_ones(app, tenant, kit):
    ports = kit[0]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        bad = [_resolved(db, scope, ports) for _ in range(3)]
        good = _resolved(db, scope, ports)
        for t in (*bad, good):
            _ask(db, scope, ports, t)
        real = confirmation.service._transition_ticket

        def broken(db_, **kw):
            if kw["ticket_id"] in {b.id for b in bad}:
                raise RuntimeError("boom")
            return real(db_, **kw)

        confirmation.service._transition_ticket = broken
        try:
            run = confirmation.settle_due(
                db, scope=scope, now=LATE, limit=1, ports=ports
            )
        finally:
            confirmation.service._transition_ticket = real
        assert (run.settled, run.failed) == (1, 3)
        assert _ticket(db, scope, good.id).status == "closed"
        assert all(_ticket(db, scope, b.id).status == "resolved" for b in bad)
        db.rollback()


def test_an_imported_asked_round_on_an_unresolved_ticket_is_refused(app, tenant, kit):
    from dotmac_ticketing.imports import ImportBatch

    scope = TenantScope(tenant)
    when = datetime(2026, 12, 1, tzinfo=UTC)
    with tenant_session(app, tenant) as db:
        batch = ImportBatch(scope)
        ids = {}
        for status in (Status.OPEN, Status.CLOSED, Status.RESOLVED):
            ids[status] = batch.ticket(
                db,
                ImportTicket(
                    id=uuid.uuid4(), number=f"X-{status.value}", title="x",
                    status=status, priority=Priority.LOW, created_at=when,
                    updated_at=when, resolved_at=when,
                ),
            )  # fmt: skip
            batch.confirmation(db, ImportConfirmation(ids[status], 1, "asked", when))
        assert batch.refused[("confirmation", "bad_state")] == 2
        assert batch.added["confirmation"] == 1
        db.rollback()


def test_commands_on_one_ticket_never_deadlock_over_many_rounds(app, tenant, kit):
    """Staff reopen (ticket, then round) against a link answer (round, then
    ticket, before the fix): many rounds, each a real race."""
    ports = kit[0]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        db.commit()
    for _ in range(12):
        with tenant_session(app, tenant) as db:
            t = _resolved(db, scope, ports)
            token = _ask(db, scope, ports, t).token
            version = _ticket(db, scope, t.id).version
            db.commit()
        out: list[str] = []

        def reopen():
            with tenant_session(app, tenant) as db:
                try:
                    actions.move_ticket(
                        db, scope=scope, actor=STAFF, holds=holds_all,
                        ticket_id=t.id, expected_version=version,
                        target=Status.OPEN, ports=ports,
                    )  # fmt: skip
                    db.commit()
                    out.append("reopened")
                except Exception as exc:
                    db.rollback()
                    out.append(type(exc).__name__)

        def answer():
            with tenant_session(app, tenant) as db:
                try:
                    confirmation.confirm(
                        db, scope=scope, actor=TicketActor("system", ref="p"),
                        holds=holds_none, ticket_id=t.id, expected_version=0,
                        via="link", proof=token, ports=ports,
                    )  # fmt: skip
                    db.commit()
                    out.append("confirmed")
                except Exception as exc:
                    db.rollback()
                    out.append(type(exc).__name__)

        threads = [threading.Thread(target=f) for f in (reopen, answer)]
        [x.start() for x in threads]
        [x.join(30) for x in threads]
        assert len(out) == 2 and not any(
            "Deadlock" in o or "Operational" in o for o in out
        ), out


def test_a_settled_round_cannot_be_deleted_even_by_the_owner(app, admin, tenant, kit):
    from sqlalchemy import text

    ports = kit[0]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        t = _resolved(db, scope, ports)
        _ask(db, scope, ports, t)
        _customer(db, scope, ports, t, confirmation.confirm)
        db.commit()
    with admin.connect() as c, pytest.raises(DBAPIError, match="never changes"):
        c.execute(
            text("DELETE FROM mod_tkt.ticket_confirmations WHERE state = 'confirmed'")
        )


def test_two_asks_at_once_give_one_round_and_a_named_refusal(app, tenant, kit):
    ports = kit[0]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        t = _resolved(db, scope, ports)
        version = _ticket(db, scope, t.id).version
        db.commit()
    out: list[str] = []

    def ask():
        with tenant_session(app, tenant) as db:
            try:
                confirmation.ask_confirmation(
                    db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
                    expected_version=version, key=uuid.uuid4().hex, ports=ports,
                )  # fmt: skip
                db.commit()
                out.append("asked")
            except (ConfirmationRefused, StaleTicketVersion) as exc:
                db.rollback()
                out.append(type(exc).__name__)

    threads = [threading.Thread(target=ask) for _ in range(2)]
    [x.start() for x in threads]
    [x.join(30) for x in threads]
    assert len(out) == 2
    assert out.count("asked") == 1


def test_opening_the_link_and_answering_in_one_save_never_deadlocks(app, tenant, kit):
    """open_link and confirm in ONE save, against a staff reopen that is slow
    between its ticket lock and its round lock: the opening must not hold the
    round while the answer waits for the ticket."""
    import time

    ports = kit[0]
    scope = TenantScope(tenant)
    with tenant_session(app, tenant) as db:
        _setup(db, scope)
        db.commit()
    real = confirmation.after_move

    def slow(*a, **k):
        time.sleep(0.8)
        return real(*a, **k)

    for _ in range(3):
        with tenant_session(app, tenant) as db:
            t = _resolved(db, scope, ports)
            token = _ask(db, scope, ports, t).token
            version = _ticket(db, scope, t.id).version
            db.commit()
        out: list[str] = []

        def reopen():
            with tenant_session(app, tenant) as db:
                try:
                    actions.move_ticket(
                        db, scope=scope, actor=STAFF, holds=holds_all,
                        ticket_id=t.id, expected_version=version,
                        target=Status.OPEN, ports=ports,
                    )  # fmt: skip
                    db.commit()
                    out.append("reopened")
                except Exception as exc:
                    db.rollback()
                    out.append(type(exc).__name__)

        def open_and_answer():
            time.sleep(0.2)
            with tenant_session(app, tenant) as db:
                try:
                    view = confirmation.open_link(db, scope=scope, token=token)
                    time.sleep(0.6)
                    confirmation.confirm(
                        db, scope=scope, actor=TicketActor("system", ref="p"),
                        holds=holds_none, ticket_id=view.ticket_id, expected_version=0,
                        via="link", proof=token, ports=ports,
                    )  # fmt: skip
                    db.commit()
                    out.append("confirmed")
                except Exception as exc:
                    db.rollback()
                    out.append(type(exc).__name__)

        confirmation.after_move = slow
        try:
            threads = [threading.Thread(target=f) for f in (reopen, open_and_answer)]
            [x.start() for x in threads]
            [x.join(30) for x in threads]
        finally:
            confirmation.after_move = real
        assert len(out) == 2 and not any(
            "Deadlock" in o or "Operational" in o for o in out
        ), out


def test_a_tenant_with_settled_rounds_can_be_removed_but_not_truncated(app, admin, kit):
    from sqlalchemy import text
    from ticketing_support import add_tenant

    ports = kit[0]
    gone = add_tenant(admin, "gone")
    scope = TenantScope(gone)
    with tenant_session(app, gone) as db:
        _setup(db, scope)
        t = _resolved(db, scope, ports)
        _ask(db, scope, ports, t)
        _customer(db, scope, ports, t, confirmation.confirm)
        db.commit()
    with admin.begin() as c:
        assert (
            c.execute(
                text("DELETE FROM public.tenants WHERE id = :t"), {"t": gone}
            ).rowcount
            == 1
        )
        left = c.execute(
            text(
                "SELECT count(*) FROM mod_tkt.ticket_confirmations WHERE tenant_id=:t"
            ),
            {"t": gone},
        ).scalar()
    assert left == 0
    # the way round the cascade stays shut: not a plain delete, not a TRUNCATE
    with admin.connect() as c, pytest.raises(DBAPIError, match="never changes"):
        c.execute(text("TRUNCATE mod_tkt.ticket_confirmations"))
