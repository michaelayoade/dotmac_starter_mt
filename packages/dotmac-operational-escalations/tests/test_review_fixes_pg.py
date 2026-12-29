"""Faults an independent review found, each pinned by a case."""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_operational_escalations import (
    ACKNOWLEDGED_EVENT,
    CANCELLED_EVENT,
    RAISED_EVENT,
    RESOLVED_EVENT,
    SKIP_ALREADY_OPEN,
    SKIP_NO_SEVERITY_ORDER,
    SKIP_SEVERITY_TOO_LONG,
    STARTING_SEVERITIES,
    Conflict,
    DraftPolicyVersion,
    EscalationEvent,
    EscalationStatus,
    ImportParticipant,
    ImportPolicy,
    ImportRoom,
    ImportVersion,
    PolicyVersionState,
    RaiseEscalation,
    SavePolicy,
    SetOwner,
    SettleEscalation,
    Subject,
    acknowledge_escalation,
    activate_version,
    cancel_for_subject,
    deactivate_policy,
    draft_version,
    due_to_send,
    history_for,
    import_participant,
    import_policy,
    import_policy_notes,
    import_room,
    participants_for,
    policies,
    raise_escalation,
    raise_for_event,
    reactivate_policy,
    resolve_escalation,
    save_policy,
    set_owner,
    set_severities,
)
from oe_support import add_tenant, tenant_session

T0 = datetime(2030, 1, 10, 9, 0, tzinfo=UTC)
TICKET = "ticket"


def make(db, scope, *, code="late", trigger="ticket.late", subject_type=TICKET, **terms):
    set_severities(db, scope=scope, words=STARTING_SEVERITIES)
    pid = save_policy(db, scope=scope, command=SavePolicy(code, code, subject_type, trigger), expected_version=None)
    v = draft_version(db, scope=scope, command=DraftPolicyVersion(policy_id=pid, level=1, channels=("EMAIL",), **terms))
    activate_version(db, scope=scope, version_id=v.id, at=T0)
    return pid, v.id


def ev(key="k", ref="t-1", at=T0, **kw):
    return EscalationEvent(TICKET, ref, "ticket.late", key, at, **kw)


def test_replacing_the_active_version_never_collides(db, scope):
    set_severities(db, scope=scope, words=STARTING_SEVERITIES)
    for n in range(25):
        pid = save_policy(db, scope=scope, command=SavePolicy(f"p{n}", "p", TICKET, f"t{n}"), expected_version=None)
        first = draft_version(db, scope=scope, command=DraftPolicyVersion(policy_id=pid, level=1, channels=("EMAIL",)))
        activate_version(db, scope=scope, version_id=first.id, at=T0)
        second = draft_version(db, scope=scope, command=DraftPolicyVersion(policy_id=pid, level=2, channels=("EMAIL",)))
        activate_version(db, scope=scope, version_id=second.id, at=T0 + timedelta(hours=1))
        assert first.state is PolicyVersionState.RETIRED and second.state is PolicyVersionState.ACTIVE


def test_a_switched_off_policy_raises_nothing_and_can_come_back(db, scope):
    pid, _ = make(db, scope)
    deactivate_policy(db, scope=scope, policy_id=pid)
    deactivate_policy(db, scope=scope, policy_id=pid)
    out = raise_for_event(db, scope=scope, event=ev())
    assert out.raised == () and out.skipped == ()
    reactivate_policy(db, scope=scope, policy_id=pid)
    assert len(raise_for_event(db, scope=scope, event=ev()).raised) == 1


def test_the_same_event_key_on_two_subjects_is_two_alerts(db, scope):
    make(db, scope)
    a = raise_for_event(db, scope=scope, event=ev(key="same", ref="t-1"))
    b = raise_for_event(db, scope=scope, event=ev(key="same", ref="t-2"))
    assert len(a.raised) == 1 and len(b.raised) == 1 and a.raised != b.raised
    assert raise_for_event(db, scope=scope, event=ev(key="same", ref="t-1")).raised == a.raised


def test_cancel_for_subject_ends_a_taken_one_too(db, scope, events):
    make(db, scope, code="a", trigger="ticket.late")
    make(db, scope, code="b", trigger="ticket.reopened")
    raise_for_event(db, scope=scope, event=ev())
    other = raise_for_event(db, scope=scope, event=EscalationEvent(TICKET, "t-1", "ticket.reopened", "k", T0))
    acknowledge_escalation(db, scope=scope, command=SettleEscalation(other.raised[0], "u", None, T0))
    assert cancel_for_subject(db, scope=scope, subject_type=TICKET, subject_reference="t-1", at=T0, reason="done") == 2
    rows = {h.trigger: h for h in history_for(db, scope=scope, subject=Subject(TICKET, "t-1"))}
    assert {h.status for h in rows.values()} == {EscalationStatus.CANCELLED}
    taken = rows["ticket.reopened"]
    assert taken.acknowledged_by_reference == "u" and taken.acknowledged_at is not None
    # and the next time it happens somebody is warned again
    assert len(raise_for_event(db, scope=scope, event=EscalationEvent(TICKET, "t-1", "ticket.reopened", "again", T0 + timedelta(days=1))).raised) == 1


def test_events_go_through_the_port(db, scope, events):
    make(db, scope)
    first = raise_for_event(db, scope=scope, event=ev(key="1")).raised[0]
    acknowledge_escalation(db, scope=scope, command=SettleEscalation(first, "u", None, T0))
    resolve_escalation(db, scope=scope, command=SettleEscalation(first, "u", "ok", T0))
    second = raise_for_event(db, scope=scope, event=ev(key="2", at=T0 + timedelta(days=1)))
    cancel_for_subject(db, scope=scope, subject_type=TICKET, subject_reference="t-1", at=T0, reason="x")
    kinds = [e.event_type for e in events.events]
    assert kinds == [RAISED_EVENT, ACKNOWLEDGED_EVENT, RESOLVED_EVENT, RAISED_EVENT, CANCELLED_EVENT]
    assert second.raised and set(events.events[0].payload) >= {"escalation_id", "subject_reference", "trigger"}
    assert "title" not in events.events[0].payload and "text" not in events.events[0].payload


def test_already_open_names_the_escalation(db, scope):
    make(db, scope)
    first = raise_for_event(db, scope=scope, event=ev(key="1")).raised[0]
    out = raise_for_event(db, scope=scope, event=ev(key="2"))
    assert out.skipped[0].reason == SKIP_ALREADY_OPEN and out.skipped[0].escalation_id == first


def test_due_to_send_is_open_only_has_a_cursor_and_no_delay_means_event_time(db, scope):
    make(db, scope)
    for n in range(5):
        raise_for_event(db, scope=scope, event=ev(key=f"k{n}", ref=f"t-{n}", at=T0 + timedelta(minutes=n)))
    first = due_to_send(db, scope=scope, now=T0 + timedelta(hours=1), limit=2)
    assert [v.send_after for v in first] == [T0, T0 + timedelta(minutes=1)]
    last = first[-1]
    rest = due_to_send(db, scope=scope, now=T0 + timedelta(hours=1), limit=10, after=(last.send_after, last.id))
    assert len(rest) == 3 and {v.id for v in first}.isdisjoint(v.id for v in rest)
    acknowledge_escalation(db, scope=scope, command=SettleEscalation(first[0].id, "u", None, T0))
    now_due = due_to_send(db, scope=scope, now=T0 + timedelta(hours=1))
    assert first[0].id not in {v.id for v in now_due} and len(now_due) == 4


def test_acknowledging_after_someone_else_resolved_is_refused_not_overwritten(engines, tenant):
    _, app = engines
    tenant_id, scope = tenant
    setup = tenant_session(app, tenant_id)
    make(setup, scope)
    esc = raise_for_event(setup, scope=scope, event=ev()).raised[0]
    setup.commit()
    stale = tenant_session(app, tenant_id)
    from sqlalchemy import select

    from dotmac_operational_escalations.models import EscalationInstance

    assert stale.scalar(select(EscalationInstance.status).where(EscalationInstance.id == esc)) is EscalationStatus.OPEN
    stale.scalar(select(EscalationInstance).where(EscalationInstance.id == esc))  # loaded, stale soon
    other = tenant_session(app, tenant_id)
    resolve_escalation(other, scope=scope, command=SettleEscalation(esc, "u", "ok", T0))
    other.commit()
    with pytest.raises(Conflict):
        acknowledge_escalation(stale, scope=scope, command=SettleEscalation(esc, "v", None, T0))
    for s in (setup, stale, other):
        s.close()


def test_two_owners_set_at_once_never_break_either_save(engines, tenant):
    _, app = engines
    tenant_id, scope = tenant
    barrier = threading.Barrier(2)
    results: list[object] = []

    def worker(ref: str) -> None:
        s = tenant_session(app, tenant_id)
        try:
            barrier.wait()
            set_owner(s, scope=scope, command=SetOwner(TICKET, "t-race", "person", ref, T0))
            s.commit()
            results.append("ok")
        except Exception as exc:  # noqa: BLE001
            results.append(exc)
        finally:
            s.close()

    threads = [threading.Thread(target=worker, args=(r,)) for r in ("a", "b")]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert results == ["ok", "ok"], results
    check = tenant_session(app, tenant_id)
    live = participants_for(check, scope=scope, subject=Subject(TICKET, "t-race"))
    assert len(live) == 1
    check.close()


def test_legacy_raise_escalation_takes_the_new_path(db, scope, events):
    pid, _ = make(db, scope, cooldown_seconds=600)
    row = raise_escalation(db, scope=scope, command=RaiseEscalation(pid, "t-1", "d1", None, T0))
    assert row.send_after == T0 and [e.event_type for e in events.events] == [RAISED_EVENT]
    with pytest.raises(Conflict, match="already_open"):
        raise_escalation(db, scope=scope, command=RaiseEscalation(pid, "t-1", "d2", None, T0))


# imports


def test_imports_refuse_what_the_module_does_not_apply_and_name_it(db, scope):
    set_severities(db, scope=scope, words=STARTING_SEVERITIES)
    base = dict(subject_type=TICKET, trigger="ticket.late")
    scoped = ImportPolicy(uuid.uuid4(), "s", "s", scope_type="region", scope_id="north", **base)
    with pytest.raises(Conflict, match="scope"):
        import_policy(db, scope=scope, command=scoped)



def test_import_participants_and_rooms(db, scope):
    owner = ImportParticipant(uuid.uuid4(), TICKET, "t-1", "owner", "primary", "person", "a", T0)
    import_participant(db, scope=scope, command=owner)
    got = participants_for(db, scope=scope, subject=Subject(TICKET, "t-1"))
    assert got[0].role == "main"
    gone = ImportParticipant(uuid.uuid4(), TICKET, "t-1", "watcher", "watcher", "team", "ops", T0, active=False)
    import_participant(db, scope=scope, command=gone)  # inactive, no left date: fine
    with pytest.raises(Conflict, match="target reference is longer than 180"):
        import_participant(db, scope=scope, command=ImportParticipant(uuid.uuid4(), TICKET, "t-1", "watcher", "w", "person", "x" * 181, T0))
    with pytest.raises(Conflict, match="provider is longer than 40"):
        import_room(db, scope=scope, command=ImportRoom(uuid.uuid4(), TICKET, "t-1", "p" * 41, "r"))


def test_downgrade_refuses_while_limits_rules_context_or_send_times_exist():
    from oe_support import alembic_config, scratch_database, setup_lock
    from sqlalchemy import create_engine, text

    from alembic import command

    with scratch_database("oedl") as (_, admin_url, _app):
        with setup_lock():
            command.upgrade(alembic_config(admin_url), "heads")
        admin = create_engine(admin_url)
        tenant = add_tenant(admin, "dl")
        pol, ver = uuid.uuid4(), uuid.uuid4()
        with admin.begin() as c:
            c.execute(text("INSERT INTO mod_escalations.escalation_policies (id, tenant_id, code, name, subject_type, trigger) VALUES (:i,:t,'P','P','T','X')"), {"i": pol, "t": tenant})
            c.execute(text("INSERT INTO mod_escalations.escalation_policy_versions (id, tenant_id, policy_id, version, level, channels, cooldown_seconds, state, minimum_affected) VALUES (:i,:t,:p,1,1,'[\"EMAIL\"]',0,'DRAFT',5)"), {"i": ver, "t": tenant, "p": pol})
        with setup_lock(), pytest.raises(RuntimeError, match="limits or channel rules"):
            command.downgrade(alembic_config(admin_url), "oe_0001_escalation_policy")
        admin.dispose()


# second review

def test_normal_is_not_a_starting_severity():
    assert "normal" not in {w.word for w in STARTING_SEVERITIES}


def test_a_switched_off_policy_cannot_be_raised_by_id(db, scope):
    pid, _ = make(db, scope)
    deactivate_policy(db, scope=scope, policy_id=pid)
    with pytest.raises(Conflict):
        raise_escalation(db, scope=scope, command=RaiseEscalation(pid, "t-1", "k", None, T0))


def test_policies_can_be_filtered_on_active(db, scope):
    pid, _ = make(db, scope)
    assert [p.active for p in policies(db, scope=scope, trigger="ticket.late")] == [True]
    deactivate_policy(db, scope=scope, policy_id=pid)
    assert [p.active for p in policies(db, scope=scope, trigger="ticket.late")] == [False]
    assert policies(db, scope=scope, trigger="ticket.late", active=True) == ()
    assert len(policies(db, scope=scope, trigger="ticket.late", active=False)) == 1


def test_a_severity_over_40_characters_is_skipped_by_name(db, scope):
    make(db, scope)
    out = raise_for_event(db, scope=scope, event=ev(severity="x" * 41))
    assert out.raised == () and [s.reason for s in out.skipped] == [SKIP_SEVERITY_TOO_LONG]


def test_a_policy_without_a_trigger_imports_and_applies_to_every_trigger(db, scope):
    set_severities(db, scope=scope, words=STARTING_SEVERITIES)
    v = ImportVersion(uuid.uuid4(), 1, 1, ("EMAIL",), PolicyVersionState.ACTIVE, activated_at=T0)
    pid = import_policy(db, scope=scope, command=ImportPolicy(uuid.uuid4(), "n", "n", TICKET, " ", versions=(v,)))
    got = {}
    for trig in ("ticket.late", "ticket.reopened"):
        out = raise_for_event(db, scope=scope, event=EscalationEvent(TICKET, "t-1", trig, "k", T0))
        assert len(out.raised) == 1
        got[trig] = out.raised[0]
    assert got["ticket.late"] != got["ticket.reopened"]
    kept = {e.trigger for e in history_for(db, scope=scope, subject=Subject(TICKET, "t-1"))}
    assert kept == {"ticket.late", "ticket.reopened"}  # each keeps the event's own trigger
    # one open alert per policy, subject and trigger
    again = raise_for_event(db, scope=scope, event=EscalationEvent(TICKET, "t-1", "ticket.late", "k2", T0))
    assert again.raised == () and [s.reason for s in again.skipped] == ["already_open"]
    assert [p.trigger for p in policies(db, scope=scope, trigger="anything")] == [None]
    with pytest.raises(Conflict):
        raise_escalation(db, scope=scope, command=RaiseEscalation(pid, "t-9", "k", None, T0))


def test_an_unknown_minimum_severity_imports_lets_any_severity_through_and_is_listed(db, scope):
    set_severities(db, scope=scope, words=STARTING_SEVERITIES)
    odd = ImportVersion(uuid.uuid4(), 1, 1, ("EMAIL",), PolicyVersionState.ACTIVE, minimum_severity="mystery", activated_at=T0)
    cmd = ImportPolicy(uuid.uuid4(), "m", "m", TICKET, "ticket.late", versions=(odd,))
    assert import_policy_notes(db, scope=scope, command=cmd) == (odd.id,)
    import_policy(db, scope=scope, command=cmd)
    low = raise_for_event(db, scope=scope, event=ev(key="a", ref="t-1", severity="info"))
    none = raise_for_event(db, scope=scope, event=ev(key="b", ref="t-2"))
    assert len(low.raised) == 1 and none.raised == ()  # as today
    with pytest.raises(Conflict, match="not in the severity order"):
        make_policy_with_minimum(db, scope)


def make_policy_with_minimum(db, scope):
    pid = save_policy(db, scope=scope, command=SavePolicy("saved", "saved", TICKET, "ticket.late"), expected_version=None)
    draft_version(db, scope=scope, command=DraftPolicyVersion(policy_id=pid, level=1, channels=("EMAIL",), minimum_severity="mystery"))


def test_an_import_with_a_minimum_needs_severity_words_and_an_existing_one_is_skipped_not_sent_to_everyone(db, scope, monkeypatch):
    v = ImportVersion(uuid.uuid4(), 1, 1, ("EMAIL",), PolicyVersionState.ACTIVE, minimum_severity="high", activated_at=T0)
    cmd = ImportPolicy(uuid.uuid4(), "h", "h", TICKET, "ticket.late", versions=(v,))
    with pytest.raises(Conflict, match="no severity words"):
        import_policy(db, scope=scope, command=cmd)
    # a policy that already holds a minimum, then the words are gone: skipped by name
    pid, _ = make(db, scope, minimum_severity="high")
    from dotmac_operational_escalations import service
    monkeypatch.setattr(service, "_vocabulary", lambda *a, **k: {})  # words never go; an old or damaged state
    out = raise_for_event(db, scope=scope, event=ev(severity="info"))
    assert out.raised == () and [s.reason for s in out.skipped] == [SKIP_NO_SEVERITY_ORDER]


def test_every_trigger_must_be_said_on_purpose():
    import inspect
    assert inspect.signature(SavePolicy).parameters["trigger"].default is inspect.Parameter.empty
