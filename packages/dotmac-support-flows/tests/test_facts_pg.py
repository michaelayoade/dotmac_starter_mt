# ruff: noqa: F811, E501, C408
"""The facts the rules are told, through one real save: tags, team and place."""

from __future__ import annotations

import uuid

import pytest
from dotmac_support_flows import (
    FlowMisconfigured,
    PlaceCode,
    TicketFacts,
    category_of,
    rule_facts,
    standard_facts,
    subcategory_of,
)
from dotmac_ticketing import actions
from dotmac_ticketing.contracts import CreateTicket
from dotmac_ticketing.lifecycle import Priority, Status
from dotmac_workforce import Candidate, SaveRule, SaveTeam
from dotmac_workforce.assignment import save_rule, save_team
from test_lock_order_pg import (  # noqa: F401  (fixtures)
    NOW,
    STAFF,
    admin,
    app,
    database,
    holds_all,
    world,
)


def _facts(**kw):
    base = dict(
        ticket_id=uuid.uuid4(), version=1, status="open", reason=None,
        priority="medium", team_id=None, person_id=None, category_path=(),
        channel=None, due_at=None, requester_ref=None, requester_label=None,
        closes=None,
    )  # fmt: skip
    return TicketFacts(**{**base, **kw})


def test_the_one_function_sends_paths_tags_team_and_leaves_out_the_empty() -> None:
    team = uuid.uuid4()
    sent = rule_facts(
        _facts(
            category_path=("wifi", "internet"), tags=("vip", "x"), team_id=team,
            extra_facts={"place": (PlaceCode("lga-1", "lga"), PlaceCode("lagos", "state"))},
            channel="phone",
        )
    )  # fmt: skip
    assert sent == {
        "priority": "medium", "category": ["wifi", "internet"], "channel": "phone",
        "status": "open", "team": str(team), "tags": ["vip", "x"],
        "place": ["lga-1", "lagos"],
    }  # fmt: skip
    bare = rule_facts(_facts(priority=None))
    assert bare == {"status": "open"}  # no empty path, tags, team or channel
    with pytest.raises(FlowMisconfigured):
        rule_facts(_facts(extra_facts={"tags": ["x"]}))


def test_a_time_target_reads_the_top_of_the_path_and_a_sub_when_there_are_two() -> None:
    assert (category_of(("wifi", "internet")), subcategory_of(("wifi", "internet"))) == (
        "internet", "wifi",
    )  # fmt: skip
    assert (category_of(("internet",)), subcategory_of(("internet",))) == (
        "internet",
        None,
    )
    assert (category_of(()), subcategory_of(())) == (None, None)
    codes = {f.key: f for f in standard_facts(("low", "high"))}
    assert codes["tags"].many and codes["place"].value_type == "place"
    assert (
        "region" not in codes and "source" not in codes and "subcategory" not in codes
    )


def test_one_real_save_matches_on_tags_team_and_place(world) -> None:  # type: ignore[no-untyped-def]
    db, scope, ports, touches, _faults, _north = world
    south = save_team(db, scope=scope, command=SaveTeam("south", "South"), key="s")
    origin = save_team(db, scope=scope, command=SaveTeam("origin", "Origin"), key="o")
    person = uuid.uuid4()
    touches.members.teams[south] = [Candidate(person)]  # type: ignore[attr-defined]
    save_rule(
        db,
        scope=scope,
        command=SaveRule(
            name="vip in lga-1 from origin",
            strategy="round_robin",
            at=NOW,
            subject_types=("ticket",),
            priority=10,
            conditions=[
                {"field_key": "tags", "operator": "in", "value": ["VIP"]},
                {"field_key": "team", "operator": "equals", "value": str(origin)},
                {"field_key": "place", "operator": "in", "value": ["lga-1"]},
            ],
            team_id=south,
            pick_role="assignee",
        ),
        key="vip",
    )
    db.flush()

    def open_one(tags, place):  # type: ignore[no-untyped-def]
        t = actions.open_ticket(
            db, scope=scope, actor=STAFF, holds=holds_all,
            command=CreateTicket(
                title="t", priority=Priority.MEDIUM, tags=tags,
                assigned_team_id=origin,
            ),
            key=uuid.uuid4().hex, ports=ports,
        ).ticket  # fmt: skip
        return t

    # the place is the application's: it is told per ticket id as the save reads it
    touches.facts.place_for_all = (
        PlaceCode("lga-1", "lga"),
        PlaceCode("lagos", "state"),
    )  # type: ignore[attr-defined]
    hit = open_one(("vip",), ("lga-1", "lagos"))
    db.flush()
    db.refresh(hit)
    # a rule only FILLS an empty team; the person comes from the rule's team
    assert hit.assigned_to_id == person and hit.assigned_team_id == origin

    touches.facts.place_for_all = (
        PlaceCode("lga-9", "lga"),
        PlaceCode("lagos", "state"),
    )  # type: ignore[attr-defined]
    miss = open_one(("vip",), ("lga-9", "lagos"))
    db.refresh(miss)
    assert miss.assigned_to_id != person  # the place did not match: the plain rule

    touches.facts.place_for_all = (
        PlaceCode("lga-1", "lga"),
        PlaceCode("lagos", "state"),
    )  # type: ignore[attr-defined]
    no_tag = open_one(("other",), ("lga-1", "lagos"))
    db.refresh(no_tag)
    assert no_tag.assigned_to_id != person
    # tags, team and place were all judged, and none was shown as wrong or missing
    assert _no_fact_is_shown_wrong(db, scope, [hit.id, miss.id, no_tag.id]) >= 9


def test_every_fact_is_plain_text_and_a_long_place_is_cut_once() -> None:
    team = uuid.uuid4()
    sent = rule_facts(
        _facts(
            team_id=team, tags=("a",),
            extra_facts={
                "place": (
                    PlaceCode("ward-3", "finer"),
                    PlaceCode("lga-1", "lga"),
                    PlaceCode("lagos", "state"),
                    PlaceCode("ng", "country"),
                )
            },
        )
    )  # fmt: skip
    assert sent["team"] == str(team) and isinstance(sent["team"], str)
    assert sent["place"] == ["lga-1", "lagos", "ng"]  # nothing finer than the LGA
    only_state = rule_facts(
        _facts(
            extra_facts={"place": (PlaceCode("lagos", "state"), PlaceCode("x", "lga"))}
        ),
        place_levels_kept=("state",),
    )
    assert only_state["place"] == ["lagos"]  # cut by level, not by position

    def plain(v):  # type: ignore[no-untyped-def]
        return isinstance(v, str) or (
            isinstance(v, list) and all(isinstance(x, str) for x in v)
        )

    assert all(plain(v) for v in sent.values())


def test_a_place_without_levels_or_with_an_unknown_level_is_refused() -> None:
    from dotmac_support_flows import FlowMisconfigured

    for bad in (
        ("lga-1", "lagos"),  # plain text
        (PlaceCode("lga-1", "district"),),  # a level nobody declared
        {"lga-1"},  # not a sequence
    ):
        with pytest.raises(FlowMisconfigured):
            rule_facts(_facts(extra_facts={"place": bad}))


def _no_fact_is_shown_wrong(db, scope, ticket_ids) -> int:  # type: ignore[no-untyped-def]
    """A wrong fact is stored as a marker and never matches, so a mistake in the
    supply is quiet: read every judged condition and refuse a wrong one."""
    from dotmac_workforce import reads

    seen = 0
    for ticket_id in ticket_ids:
        for decision in reads.decisions_for(
            db, scope=scope, subject_type="ticket", subject_reference=str(ticket_id)
        ):
            for step in decision.trace:
                for condition in step.get("conditions", ()):
                    seen += 1
                    assert condition["result"] in ("matched", "not_matched"), condition
    return seen


def _coded(codes):
    """Codes (coarsest first, as the list gives them) as PlaceCodes, nearest
    first, with their levels."""
    levels = ("country", "state", "lga")
    return tuple(
        PlaceCode(code, level)
        for code, level in reversed(list(zip(codes, levels, strict=True)))
    )


def _real_paths():
    import json
    from pathlib import Path

    data = json.loads(
        (Path(__file__).parent / "data/places_ng_sample.json").read_text()
    )
    return [p for p in data["places"] if p["kind"] == "lga"]


def test_the_place_cut_keeps_the_lga_and_the_state_and_drops_a_street() -> None:
    """The list gives paths COARSEST first (NG, state, LGA); the wiring is told
    NEAREST first, as the condition shape says, so the application reverses it.
    A street under the LGA is finer than anything the rules may keep."""
    for place in _real_paths():
        country, state, lga = place["path"]
        for finer in (["street-9"], ["ward-3", "street-9"]):
            sent = rule_facts(
                _facts(
                    extra_facts={
                        "place": (
                            *(PlaceCode(f, "finer") for f in finer),
                            *_coded(place["path"]),
                        )
                    }
                )
            )["place"]
            assert sent == [lga, state, country]
            assert not set(sent) & set(finer)
        # a narrower setting keeps the coarsest, never the finest
        assert rule_facts(
            _facts(extra_facts={"place": _coded(place["path"])}),
            place_levels_kept=("country", "state"),
        )["place"] == [state, country]  # fmt: skip


def test_no_path_finer_than_the_lga_reaches_a_stored_decision(world) -> None:  # type: ignore[no-untyped-def]
    from dotmac_workforce import reads as _r

    db, scope, ports, touches, _faults, _north = world
    place = _real_paths()[0]
    nearest = list(reversed(place["path"]))
    touches.facts.place_for_all = (
        PlaceCode("street-9", "finer"),
        *_coded(place["path"]),
    )  # type: ignore[attr-defined]
    ticket = actions.open_ticket(
        db, scope=scope, actor=STAFF, holds=holds_all,
        command=CreateTicket(title="t", priority=Priority.MEDIUM),
        key=uuid.uuid4().hex, ports=ports,
    ).ticket  # fmt: skip
    kept = []
    for decision in _r.decisions_for(
        db, scope=scope, subject_type="ticket", subject_reference=str(ticket.id)
    ):
        kept.append(decision.facts.get("place"))
    assert kept and all("street-9" not in (p or []) for p in kept)
    assert kept[0] == nearest


def test_a_team_set_by_hand_does_not_rerun_the_rules(world) -> None:  # type: ignore[no-untyped-def]
    """As today: an update that sets the team itself is not judged again, even if
    the tenant listed the team among the facts that rerun."""
    from dotmac_workforce import SaveAssignmentSettings
    from dotmac_workforce import reads as _r
    from dotmac_workforce.assignment import save_assignment_settings

    db, scope, ports, _touches, _faults, _north = world
    save_assignment_settings(
        db, scope=scope,
        command=SaveAssignmentSettings(
            "ticket", NOW, enabled=True, rerun_facts=("priority", "team")
        ),
        expected_version=1,
    )  # fmt: skip
    t = actions.open_ticket(
        db, scope=scope, actor=STAFF, holds=holds_all,
        command=CreateTicket(title="t", priority=Priority.MEDIUM),
        key=uuid.uuid4().hex, ports=ports,
    ).ticket  # fmt: skip

    def judged() -> int:
        return len(
            list(
                _r.decisions_for(
                    db, scope=scope, subject_type="ticket", subject_reference=str(t.id)
                )
            )
        )

    before = judged()
    other = save_team(db, scope=scope, command=SaveTeam("other", "Other"), key="t2")
    db.refresh(t)
    actions.assign(
        db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
        expected_version=t.version, assignee_id=None, team_id=other, ports=ports,
    )  # fmt: skip
    assert judged() == before


def test_the_application_can_ask_for_the_rules_again(world) -> None:  # type: ignore[no-untyped-def]
    """Today's "auto assign" button: a request, whatever changed or not."""
    from dotmac_workforce import reads as _r

    db, scope, ports, touches, _faults, _north = world
    t = actions.open_ticket(
        db, scope=scope, actor=STAFF, holds=holds_all,
        command=CreateTicket(title="t", priority=Priority.MEDIUM),
        key=uuid.uuid4().hex, ports=ports,
    ).ticket  # fmt: skip

    def judged() -> int:
        return len(
            list(
                _r.decisions_for(
                    db, scope=scope, subject_type="ticket", subject_reference=str(t.id)
                )
            )
        )

    before = judged()
    touches.flow.rerun_rules(db, scope, t.id, NOW)  # type: ignore[attr-defined]
    assert judged() == before + 1


def _judged(db, scope, t):
    from dotmac_workforce import reads as _r

    return len(
        list(
            _r.decisions_for(
                db, scope=scope, subject_type="ticket", subject_reference=str(t.id)
            )
        )
    )


def test_any_staff_update_reruns_the_rules_unless_it_sets_the_team(world) -> None:  # type: ignore[no-untyped-def]
    """Today's behaviour is the starting setting: a title edit, a tag-only edit
    and a status move all rerun; a team set by hand and a reply do not."""
    from dotmac_ticketing.contracts import TicketEdit

    db, scope, ports, _touches, _faults, _north = world
    t = actions.open_ticket(
        db, scope=scope, actor=STAFF, holds=holds_all,
        command=CreateTicket(title="t", priority=Priority.MEDIUM),
        key=uuid.uuid4().hex, ports=ports,
    ).ticket  # fmt: skip
    seen = [_judged(db, scope, t)]

    def edit(**changes):
        db.refresh(t)
        actions.edit_ticket(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=t.version, edit=TicketEdit(**changes), ports=ports,
        )  # fmt: skip
        seen.append(_judged(db, scope, t))

    edit(title="a new title")
    edit(tags=("vip",))  # a tag-only edit
    db.refresh(t)
    actions.move_ticket(
        db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
        expected_version=t.version, target=Status.PENDING,
        reason="awaiting_third_party", ports=ports,
    )  # fmt: skip
    seen.append(_judged(db, scope, t))
    assert seen == [seen[0], seen[0] + 1, seen[0] + 2, seen[0] + 3], seen


def test_a_tag_only_edit_reruns_under_the_facts_setting(world):  # type: ignore[no-untyped-def]
    """With the narrower setting, a tag change counts as a changed fact and a
    title change does not."""
    from dataclasses import replace

    from dotmac_ticketing.contracts import TicketEdit
    from dotmac_workforce import SaveAssignmentSettings
    from dotmac_workforce.assignment import save_assignment_settings

    db, scope, ports, touches, _faults, _north = world
    touches.flow.config = replace(touches.flow.config, rerun_mode="facts")
    save_assignment_settings(
        db, scope=scope,
        command=SaveAssignmentSettings(
            "ticket", NOW, enabled=True, rerun_facts=("tags",)
        ),
        expected_version=1,
    )  # fmt: skip
    t = actions.open_ticket(
        db, scope=scope, actor=STAFF, holds=holds_all,
        command=CreateTicket(title="t", priority=Priority.MEDIUM),
        key=uuid.uuid4().hex, ports=ports,
    ).ticket  # fmt: skip
    seen = [_judged(db, scope, t)]
    for edit in (TicketEdit(title="x"), TicketEdit(tags=("vip",))):
        db.refresh(t)
        actions.edit_ticket(
            db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
            expected_version=t.version, edit=edit, ports=ports,
        )  # fmt: skip
        seen.append(_judged(db, scope, t))
    assert seen == [seen[0], seen[0], seen[0] + 1], seen


def test_adding_a_helper_reruns_the_rules_like_any_staff_update(world) -> None:  # type: ignore[no-untyped-def]
    from dotmac_ticketing import people

    db, scope, ports, _touches, _faults, _north = world
    t = actions.open_ticket(
        db, scope=scope, actor=STAFF, holds=holds_all,
        command=CreateTicket(title="t", priority=Priority.MEDIUM),
        key=uuid.uuid4().hex, ports=ports,
    ).ticket  # fmt: skip
    before = _judged(db, scope, t)
    db.refresh(t)
    people.add_person(
        db, scope=scope, actor=STAFF, holds=holds_all, ticket_id=t.id,
        expected_version=t.version, role="helper", person_id=uuid.uuid4(), ports=ports,
    )  # fmt: skip
    assert _judged(db, scope, t) == before + 1
