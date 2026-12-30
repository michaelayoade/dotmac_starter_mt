"""The event surface on PostgreSQL: policies, raising, owners, watchers, rooms,
imports and reads. Every date and id here is made up."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_operational_escalations import (
    SKIP_ALREADY_OPEN,
    SKIP_BELOW_AFFECTED,
    SKIP_BELOW_SEVERITY,
    SKIP_COOLDOWN,
    SKIP_NO_ACTIVE_VERSION,
    SKIP_NOT_FLAGGED,
    SKIP_SEVERITY_UNKNOWN,
    STARTING_SEVERITIES,
    set_severities,
    AddWatcher,
    ChannelRule,
    Conflict,
    DraftPolicyVersion,
    EscalationEvent,
    EscalationStatus,
    ImportInstance,
    ImportParticipant,
    ImportPolicy,
    ImportRoom,
    ImportVersion,
    LinkRoom,
    PolicyVersionState,
    RemoveWatcher,
    SavePolicy,
    SetOwner,
    Subject,
    UnlinkRoom,
    activate_version,
    cancel_for_subject,
    draft_version,
    due_to_send,
    history_for,
    import_instance,
    import_participant,
    import_policy,
    import_room,
    link_room,
    open_for,
    participants_for,
    policies,
    raise_for_event,
    remove_watcher,
    rooms_for,
    save_policy,
    set_owner,
    severities,
    unlink_room,
)
from dotmac_operational_escalations.contracts import RaiseEscalation
from dotmac_operational_escalations.service import raise_escalation
from sqlalchemy.exc import IntegrityError

T0 = datetime(2030, 1, 10, 9, 0, tzinfo=UTC)
TICKET = "ticket"


def words(db, scope):
    set_severities(db, scope=scope, words=STARTING_SEVERITIES)


def policy(db, scope, *, code="late", subject_type=TICKET, trigger="ticket.late", **terms):
    words(db, scope)
    pid = save_policy(
        db,
        scope=scope,
        command=SavePolicy(code, code, subject_type, trigger),
        expected_version=None,
    )
    version = draft_version(
        db,
        scope=scope,
        command=DraftPolicyVersion(
            policy_id=pid,
            level=terms.pop("level", 1),
            channels=terms.pop("channels", ("EMAIL",)),
            **terms,
        ),
    )
    activate_version(db, scope=scope, version_id=version.id, at=T0)
    return pid, version.id


def event(key="e1", *, ref="t-1", at=T0, **kw):
    return EscalationEvent(TICKET, ref, "ticket.late", key, at, **kw)


def test_save_policy_creates_changes_and_is_idempotent(db, scope):
    cmd = SavePolicy("p", "Policy", None, "Ticket.Late")
    pid = save_policy(db, scope=scope, command=cmd, expected_version=None)
    assert save_policy(db, scope=scope, command=cmd, expected_version=None) == pid
    renamed = SavePolicy("p", "Other", None, "Ticket.Late")
    with pytest.raises(Conflict):
        save_policy(db, scope=scope, command=renamed, expected_version=None)
    with pytest.raises(Conflict):
        save_policy(db, scope=scope, command=renamed, expected_version=7)
    save_policy(db, scope=scope, command=renamed, expected_version=1)
    with pytest.raises(Conflict):
        save_policy(db, scope=scope, command=cmd, expected_version=1)  # stale
    assert policies(db, scope=scope, trigger="Ticket.Late") == ()  # no active version


def test_a_policy_with_versions_keeps_its_trigger(db, scope):
    pid, _ = policy(db, scope)
    with pytest.raises(Conflict):
        save_policy(
            db,
            scope=scope,
            command=SavePolicy("late", "late", TICKET, "other"),
            expected_version=1,
        )


def test_raise_and_replay(db, scope):
    pid, vid = policy(db, scope, unresolved_after_seconds=3600)
    out = raise_for_event(db, scope=scope, event=event(affected=3, context={"zone": "z1"}))
    assert len(out.raised) == 1 and out.skipped == ()
    again = raise_for_event(db, scope=scope, event=event())
    assert again.raised == out.raised
    view = history_for(db, scope=scope, subject=Subject(TICKET, "t-1"))[0]
    assert view.policy_id == pid and view.policy_version_id == vid
    assert view.send_after == T0 + timedelta(hours=1)
    assert view.context == {"zone": "z1"} and view.affected == 3
    assert view.status is EscalationStatus.OPEN


def test_gates_report_a_reason_and_never_raise(db, scope):
    pid, _ = policy(
        db,
        scope,
        code="gated",
        minimum_severity="high",
        minimum_affected=5,
        flagged_only=True,
        cooldown_seconds=600,
    )
    reasons = lambda out: [s.reason for s in out.skipped]  # noqa: E731
    run = lambda **kw: raise_for_event(db, scope=scope, event=event(**kw))  # noqa: E731
    assert reasons(run(key="a", severity="low", affected=9, flagged=True)) == [SKIP_BELOW_SEVERITY]
    assert reasons(run(key="b", severity="high", affected=1, flagged=True)) == [SKIP_BELOW_AFFECTED]
    assert reasons(run(key="c", severity="critical", affected=9)) == [SKIP_NOT_FLAGGED]
    assert reasons(run(key="d", severity="mystery", affected=9, flagged=True)) == [SKIP_SEVERITY_UNKNOWN]
    assert reasons(run(key="d2", affected=9, flagged=True)) == [SKIP_SEVERITY_UNKNOWN]
    first = run(key="e", severity="critical", affected=9, flagged=True)
    assert len(first.raised) == 1
    assert reasons(run(key="f", severity="critical", affected=9, flagged=True)) == [SKIP_ALREADY_OPEN]
    cancel_for_subject(
        db, scope=scope, subject_type=TICKET, subject_reference="t-1", at=T0, reason="done"
    )
    inside = run(key="g", severity="critical", affected=9, flagged=True, at=T0 + timedelta(minutes=5))
    assert reasons(inside) == [SKIP_COOLDOWN] and inside.raised == ()
    after = run(key="h", severity="critical", affected=9, flagged=True, at=T0 + timedelta(minutes=11))
    assert len(after.raised) == 1


def test_severity_words_share_ranks_and_a_minimum_must_be_in_the_order(db, scope):
    policy(db, scope, minimum_severity="Medium")  # starting data: medium shares warning's rank
    out = raise_for_event(db, scope=scope, event=event(key="a", severity=" WARNING "))
    assert len(out.raised) == 1
    miss = raise_for_event(db, scope=scope, event=event(key="b", ref="t-2", severity="minor"))
    assert [s.reason for s in miss.skipped] == [SKIP_BELOW_SEVERITY]
    with pytest.raises(Conflict, match="not in the severity order"):
        policy(db, scope, code="odd", minimum_severity="mystery")
    assert [w.word for w in severities(db, scope=scope)][:3] == ["info", "low", "minor"]


def test_the_clock_modules_late_word_is_in_the_order_and_normal_is_not(db, scope):
    words(db, scope)
    known = {w.word for w in severities(db, scope=scope)}
    assert "high" in known and "normal" not in known


def test_a_policy_without_an_active_version_is_skipped(db, scope):
    pid = save_policy(
        db, scope=scope, command=SavePolicy("d", "d", None, "ticket.late"), expected_version=None
    )
    out = raise_for_event(db, scope=scope, event=event())
    assert out.skipped[0].policy_id == pid and out.skipped[0].reason == SKIP_NO_ACTIVE_VERSION


def test_a_policy_for_any_subject_matches_every_type(db, scope):
    policy(db, scope, subject_type=None)
    out = raise_for_event(db, scope=scope, event=EscalationEvent("project", "p-1", "ticket.late", "k", T0))
    assert len(out.raised) == 1


def test_context_refuses_text_and_nesting(db, scope):
    policy(db, scope)
    for bad in ({"a": ["x"]}, {"a": {"b": 1}}, {"a": "x" * 500}, {"": 1}):
        with pytest.raises(Conflict):
            raise_for_event(db, scope=scope, event=event(context=bad))


def test_naive_times_are_refused(db, scope):
    policy(db, scope)
    with pytest.raises(ValueError):
        raise_for_event(db, scope=scope, event=event(at=datetime(2030, 1, 1)))


def test_cancel_for_subject_counts_and_needs_a_reason(db, scope):
    policy(db, scope)
    raise_for_event(db, scope=scope, event=event())
    with pytest.raises(ValueError):
        cancel_for_subject(
            db, scope=scope, subject_type=TICKET, subject_reference="t-1", at=T0, reason=" "
        )
    args = dict(scope=scope, subject_type=TICKET, subject_reference="t-1", at=T0, reason="merged")
    assert cancel_for_subject(db, **args) == 1
    assert cancel_for_subject(db, **args) == 0
    row = history_for(db, scope=scope, subject=Subject(TICKET, "t-1"))[0]
    assert row.status is EscalationStatus.CANCELLED and row.settlement_reason == "merged"


def test_the_database_allows_one_live_row_per_policy_subject_trigger(db, scope):
    pid, vid = policy(db, scope)
    raise_for_event(db, scope=scope, event=event())
    with pytest.raises(Conflict):  # the legacy command refuses first
        raise_escalation(
            db, scope=scope, command=RaiseEscalation(pid, "t-1", "other-key", None, T0)
        )
    ok = raise_escalation(
        db, scope=scope, command=RaiseEscalation(pid, "t-2", "other-key", None, T0)
    )
    assert ok.policy_id == pid


def test_owner_is_one_main_owner_replaced_and_unset(db, scope):
    s = dict(subject_type=TICKET, subject_reference="t-1")
    first = set_owner(db, scope=scope, command=SetOwner(**s, target_kind="person", target_ref="a", at=T0))
    same = set_owner(db, scope=scope, command=SetOwner(**s, target_kind="person", target_ref="a", at=T0))
    assert same.id == first.id
    later = T0 + timedelta(hours=1)
    second = set_owner(db, scope=scope, command=SetOwner(**s, target_kind="person", target_ref="b", at=later))
    live = participants_for(db, scope=scope, subject=Subject(TICKET, "t-1"))
    assert [p.id for p in live] == [second.id]
    both = participants_for(db, scope=scope, subject=Subject(TICKET, "t-1"), active_only=False)
    assert len(both) == 2 and sum(not p.active for p in both) == 1
    assert set_owner(db, scope=scope, command=SetOwner(**s, target_kind=None, target_ref=None, at=later)) is None
    assert participants_for(db, scope=scope, subject=Subject(TICKET, "t-1")) == ()
    with pytest.raises(Conflict):
        set_owner(db, scope=scope, command=SetOwner(**s, target_kind="person", target_ref=None, at=later))
    set_owner(db, scope=scope, command=SetOwner(**s, target_kind="person", target_ref="c", at=later))
    # a slightly earlier time never breaks the save: the later time stands
    d = set_owner(db, scope=scope, command=SetOwner(**s, target_kind="person", target_ref="d", at=T0 - timedelta(days=1)))
    gone = [p for p in participants_for(db, scope=scope, subject=Subject(TICKET, "t-1"), active_only=False) if p.target_ref == "c"][0]
    assert d.active and gone.left_at == later


def test_watchers_add_twice_remove_and_readd(db, scope):
    w = dict(subject_type=TICKET, subject_reference="t-1", target_kind="team", target_ref="ops")
    a = add_watcher_(db, scope, w)
    assert add_watcher_(db, scope, w).id == a.id
    assert remove_watcher(db, scope=scope, command=RemoveWatcher(**w, at=T0 + timedelta(minutes=1))).active is False
    assert remove_watcher(db, scope=scope, command=RemoveWatcher(**w, at=T0)) is None
    b = add_watcher_(db, scope, w)
    assert b.id != a.id
    assert len(participants_for(db, scope=scope, subject=Subject(TICKET, "t-1"))) == 1


def add_watcher_(db, scope, w):
    from dotmac_operational_escalations import add_watcher

    return add_watcher(db, scope=scope, command=AddWatcher(**w, at=T0))


def test_rooms_link_unlink_and_relink(db, scope):
    r = dict(subject_type=TICKET, subject_reference="t-1", provider="chat", room_ref="room-9", at=T0)
    a = link_room(db, scope=scope, command=LinkRoom(**r, label="Ticket 1"))
    assert link_room(db, scope=scope, command=LinkRoom(**r)).id == a.id
    assert unlink_room(db, scope=scope, command=UnlinkRoom(**r)).active is False
    assert unlink_room(db, scope=scope, command=UnlinkRoom(**r)) is None
    assert rooms_for(db, scope=scope, subject=Subject(TICKET, "t-1")) == ()
    b = link_room(db, scope=scope, command=LinkRoom(**r))
    assert b.id != a.id
    assert len(rooms_for(db, scope=scope, subject=Subject(TICKET, "t-1"), active_only=False)) == 2


def test_reads_open_for_many_due_to_send_and_policies(db, scope):
    pid, _ = policy(db, scope, unresolved_after_seconds=60, channel_rules=(ChannelRule("EMAIL", ("owner",), ("lead",)),))
    for ref in ("t-1", "t-2", "t-3"):
        raise_for_event(db, scope=scope, event=event(key=ref, ref=ref))
    cancel_for_subject(db, scope=scope, subject_type=TICKET, subject_reference="t-3", at=T0, reason="x")
    got = open_for(db, scope=scope, subjects=[Subject(TICKET, "t-1"), Subject(TICKET, "t-3"), Subject(TICKET, "none")])
    assert list(got) == [Subject(TICKET, "t-1")]
    assert open_for(db, scope=scope, subjects=[]) == {}
    assert due_to_send(db, scope=scope, now=T0) == ()
    due = due_to_send(db, scope=scope, now=T0 + timedelta(minutes=2))
    assert {d.subject_reference for d in due} == {"t-1", "t-2"}
    assert len(due_to_send(db, scope=scope, now=T0 + timedelta(minutes=2), limit=1)) == 1
    (view,) = policies(db, scope=scope, trigger="ticket.late", subject_type=TICKET)
    assert view.id == pid and view.channel_rules[0].roles == ("lead",)
    assert policies(db, scope=scope, trigger="ticket.late", subject_type="other") == ()


def test_a_channel_rule_must_name_a_requested_channel(db, scope):
    with pytest.raises(Conflict):
        policy(db, scope, channel_rules=(ChannelRule("SMS"),))


def test_imports_are_idempotent_and_keep_ids(db, scope):
    pid, vid, iid = (uuid.uuid4() for _ in range(3))
    pol = ImportPolicy(
        pid, "imp", "Imported", TICKET, "ticket.late",
        versions=(ImportVersion(vid, 1, 2, ("EMAIL",), PolicyVersionState.ACTIVE, activated_at=T0),),
    )
    assert import_policy(db, scope=scope, command=pol) == pid
    assert import_policy(db, scope=scope, command=pol) == pid
    inst = ImportInstance(
        iid, vid, TICKET, "t-9", "ticket.late", 2, "legacy-1", EscalationStatus.RESOLVED, T0,
        settled_at=T0 + timedelta(hours=1), settlement_reason="fixed", context={"zone": "z"},
    )
    assert import_instance(db, scope=scope, command=inst) == iid
    assert import_instance(db, scope=scope, command=inst) == iid
    assert history_for(db, scope=scope, subject=Subject(TICKET, "t-9"))[0].policy_id == pid
    with pytest.raises(Conflict):  # live without settlement is fine, settled without is not
        import_instance(
            db, scope=scope,
            command=ImportInstance(uuid.uuid4(), vid, TICKET, "t-8", "ticket.late", 1, "x", EscalationStatus.RESOLVED, T0),
        )
    pa = ImportParticipant(uuid.uuid4(), TICKET, "t-9", "owner", "main", "person", "a", T0)
    assert import_participant(db, scope=scope, command=pa) == pa.id
    assert import_participant(db, scope=scope, command=pa) == pa.id
    with pytest.raises(Conflict):
        import_participant(db, scope=scope, command=ImportParticipant(uuid.uuid4(), TICKET, "t-9", "boss", "main", "person", "a", T0))
    rm = ImportRoom(uuid.uuid4(), TICKET, "t-9", "chat", "r1")
    assert import_room(db, scope=scope, command=rm) == rm.id
    assert import_room(db, scope=scope, command=rm) == rm.id
    with pytest.raises(Conflict):
        import_room(db, scope=scope, command=ImportRoom(uuid.uuid4(), TICKET, "t-9", "chat", "r1"))
    with pytest.raises(Conflict):
        import_policy(db, scope=scope, command=ImportPolicy(pid, "different", "x", TICKET, "t"))


def test_a_second_main_owner_is_a_database_error(db, scope):
    for ref in ("a", "b"):
        import_participant(db, scope=scope, command=ImportParticipant(uuid.uuid4(), TICKET, "t-1", "owner", "main", "person", ref, T0)) if ref == "a" else None
    with pytest.raises(Conflict):
        import_participant(db, scope=scope, command=ImportParticipant(uuid.uuid4(), TICKET, "t-1", "owner", "main", "person", "b", T0))
