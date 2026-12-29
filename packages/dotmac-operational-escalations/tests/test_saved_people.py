"""Owners, watchers and rooms behave as today's Sub code does. The cases in
`cases/sub_saved_people.json` were produced by running Sub's own `set_owner`,
`add_watcher` and `link_room` (see `cases/generate_sub_people.py.txt`)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from dotmac_operational_escalations import (
    AddWatcher,
    LinkRoom,
    SetOwner,
    Subject,
    add_watcher,
    link_room,
    participants_for,
    rooms_for,
    set_owner,
)

CASES = json.loads((Path(__file__).parent / "cases/sub_saved_people.json").read_text())["cases"]
T0 = datetime(2030, 1, 10, 9, 0, tzinfo=UTC)
SUB = Subject("ticket", "t-1")


def _target(step):
    for key, kind in (("person", "person"), ("team", "team"), ("subscriber", "subscriber")):
        if key in step:
            return kind, f"a0000000-0000-4000-8000-{step[key]:012d}"
    return "duty_role", step["duty_role"]


def _snapshot(db, scope):
    people = participants_for(db, scope=scope, subject=SUB)
    return {
        "owners": sorted([p.target_kind, p.target_ref] for p in people if p.part == "owner"),
        "watchers": sorted([p.target_kind, p.target_ref] for p in people if p.part == "watcher"),
        "rooms": sorted([r.provider, r.room_ref] for r in rooms_for(db, scope=scope, subject=SUB)),
    }


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_owners_watchers_and_rooms_match_sub(db, scope, case) -> None:
    for n, (step, expected) in enumerate(zip(case["steps"], case["today"], strict=True)):
        at = T0 + timedelta(minutes=n)
        if step["op"] == "owner":
            kind, ref = _target(step)
            set_owner(db, scope=scope, command=SetOwner("ticket", "t-1", kind, ref, at))
        elif step["op"] == "watch":
            kind, ref = _target(step)
            add_watcher(db, scope=scope, command=AddWatcher("ticket", "t-1", kind, ref, at))
        else:
            link_room(db, scope=scope, command=LinkRoom("ticket", "t-1", step["provider"], step["room"], at))
        assert _snapshot(db, scope) == expected, (case["name"], step)


def test_repeating_an_event_sends_one_alert_and_a_second_waits_for_the_first(db, scope) -> None:
    """Repeat sending: the same event again is the same escalation, and a new
    event while one is open raises nothing (the delivery owner then sees one
    row due, once)."""
    from dotmac_operational_escalations import (
        STARTING_SEVERITIES,
        DraftPolicyVersion,
        EscalationEvent,
        SavePolicy,
        activate_version,
        draft_version,
        due_to_send,
        raise_for_event,
        save_policy,
        set_severities,
    )

    set_severities(db, scope=scope, words=STARTING_SEVERITIES)
    pid = save_policy(db, scope=scope, command=SavePolicy("p", "p", "ticket", "ticket.late"), expected_version=None)
    version = draft_version(db, scope=scope, command=DraftPolicyVersion(policy_id=pid, level=1, channels=("EMAIL",)))
    activate_version(db, scope=scope, version_id=version.id, at=T0)
    first = raise_for_event(db, scope=scope, event=EscalationEvent("ticket", "t-1", "ticket.late", "a", T0))
    again = raise_for_event(db, scope=scope, event=EscalationEvent("ticket", "t-1", "ticket.late", "a", T0))
    other = raise_for_event(db, scope=scope, event=EscalationEvent("ticket", "t-1", "ticket.late", "b", T0))
    assert again.raised == first.raised and other.raised == ()
    assert len(due_to_send(db, scope=scope, now=T0)) == 1
