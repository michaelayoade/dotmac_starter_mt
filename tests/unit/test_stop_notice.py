"""No prepaid service stops for money before its customer was told: the message
handed over and the set days passed, or nobody reachable for the set days."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from dotmac_kernel import action_preview, record_kind
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.list_action import ActionTarget, run_target
from dotmac_kernel.lists import (
    STAFF,
    ActionField,
    ActionKind,
    ActionRefused,
    ActionSpec,
    ListContext,
    ListSpecError,
    SaidRefusal,
    Worked,
)
from dotmac_kernel.settings_models import DomainSetting
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_money_flows import charging_switch, service_stops, stop_presses
from dotmac_money_flows import service_stops_link as link
from dotmac_services import notices
from dotmac_services import stop_told_answer as told
from dotmac_services.contracts import ServiceStatus
from dotmac_subscriptions import settings as subscription_settings
from dotmac_subscriptions import stop_told_answer as answer
from dotmac_subscriptions import stop_warnings
from dotmac_template_studio import notice_service

TENANT = uuid.uuid4()
REF = str(uuid.uuid4())
LAGOS = ZoneInfo("Africa/Lagos")


@pytest.fixture(autouse=True)
def _lock_open(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(charging_switch, "PROVEN", True)  # the lock: its own cases


def _at(day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(2027, 1, day, hour, minute, tzinfo=UTC)


class _Db:
    def __init__(self, rows: list) -> None:
        self.rows = rows

    def scalars(self, query):
        return list(self.rows)


def _service(monkeypatch, *, state: str, handed=None, first=None, kept=False):
    monkeypatch.setattr(told, "kept_on", lambda *a: kept)
    monkeypatch.setattr(
        told, "notice_state", stand_in(told.notice_state, lambda *a: state)
    )
    monkeypatch.setattr(
        told, "notice_accepted_at", stand_in(told.notice_accepted_at, lambda *a: handed)
    )
    monkeypatch.setattr(
        told,
        "notice_unreached_since",
        stand_in(told.notice_unreached_since, lambda *a: first),
    )
    return _Db([SimpleNamespace(id=uuid.uuid4(), status=ServiceStatus.ACTIVE)])


def _free(db, now, *, stops_on=date(2027, 1, 13), days=3, unreached=14, since=None):
    return told.TOLD.free_from(
        db,
        TENANT,
        REF,
        stops_on=stops_on,
        since=since,
        days=days,
        unreached_days=unreached,
        now=now,
    )


def test_handed_over_stops_full_days_later(monkeypatch) -> None:
    db = _service(monkeypatch, state="accepted", handed=_at(10, 9))
    assert _free(db, _at(10, 10)) == _at(13, 9)


def test_handed_over_before_the_notice_began_does_not_count(monkeypatch) -> None:
    """Stops were off in between: the run's own notice starts anew."""
    db = _service(monkeypatch, state="accepted", handed=_at(1))
    assert _free(db, _at(10), since=_at(9)) is None


@pytest.mark.parametrize("state", ["", "failed", "suppressed", "unknown"])
def test_not_handed_over_is_not_told(monkeypatch, state) -> None:
    db = _service(monkeypatch, state=state)
    assert _free(db, _at(30)) is None


@pytest.mark.parametrize(("days_on", "stops"), [(13, False), (14, True), (15, True)])
def test_nobody_reached_stops_after_fourteen_days(monkeypatch, days_on, stops) -> None:
    db = _service(monkeypatch, state="suppressed", first=_at(2, 8))
    found = _free(db, _at(2, 8) + timedelta(days=days_on))
    assert found == (_at(16, 8) if stops else None)


def test_zero_days_leaves_it_to_a_person(monkeypatch) -> None:
    db = _service(monkeypatch, state="suppressed", first=_at(1))
    assert _free(db, _at(31), unreached=0) is None


def test_a_service_that_is_not_on_is_owed_no_notice(monkeypatch) -> None:
    db = _service(monkeypatch, state="")
    db.rows = []
    assert _free(db, _at(10), stops_on=None) == _at(10)


def test_without_a_notice_a_running_service_is_not_told(monkeypatch) -> None:
    db = _service(monkeypatch, state="accepted", handed=_at(1))
    assert _free(db, _at(10), stops_on=None) is None


class _Rows:
    def __init__(self, rows: list) -> None:
        self.rows = rows

    def all(self) -> list:
        return self.rows


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        (["failed", "failed"], _at(2)),
        (["failed", ""], None),  # one still on its way
        (["failed", "accepted"], None),  # one was handed over
    ],
)
def test_the_first_failure_counts_only_while_nothing_is_under_way(
    monkeypatch, states, expected
) -> None:
    rows = [
        SimpleNamespace(
            dedupe_key=f"k:{number}",
            status="no_address",
            reason="",
            dispatch_id=None,
            created_at=_at(2 + number),
        )
        for number in range(len(states))
    ]
    monkeypatch.setattr(
        notice_service,
        "message_state",
        lambda db, t, code, key: states[int(key.split(":")[1])],
    )
    db = SimpleNamespace(scalars=lambda query: _Rows(rows))
    found = notice_service.message_unreached_since(db, TENANT, "code", "k:")
    assert found == expected


def _unsent(monkeypatch, status: str, reason: str):
    row = SimpleNamespace(
        dedupe_key="k",
        status=status,
        reason=reason,
        dispatch_id=None,
        created_at=_at(2),
    )
    monkeypatch.setattr(
        notice_service,
        "message_state",
        stand_in(notice_service.message_state, lambda *a: "suppressed"),
    )
    db = SimpleNamespace(scalars=lambda query: _Rows([row]))
    return notice_service.message_unreached_since(db, TENANT, "code", "k")


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        ("no_recipient", "switched_off"),
        ("no_recipient", "no_channel"),
        ("stale", "late"),
        ("failed", "no_text"),
        ("failed", "channel_unavailable"),
    ],
)
def test_our_own_doing_is_not_a_customer_nobody_reaches(
    monkeypatch, status, reason
) -> None:
    assert _unsent(monkeypatch, status, reason) is None


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        ("no_address", ""),
        ("opted_out", ""),
        ("no_recipient", "nobody_named"),
    ],
)
def test_a_customer_nobody_can_write_to_is_not_reached(
    monkeypatch, status, reason
) -> None:
    assert _unsent(monkeypatch, status, reason) == _at(2)


def _run(monkeypatch, mark, *, now, free=None, off=True, warn=True):
    """One service that waits, through the run; what it sent and said."""
    sent: list = []
    said: list = []
    asked: list = []
    held = [mark]

    def new_mark(db, tenant, ref):
        if held[0] is None:
            held[0] = SimpleNamespace(
                told=False, stops_on=None, seen_at=None, created_at=None
            )
        return held[0]

    def delete(row):
        held[0] = None

    db = SimpleNamespace(delete=delete, flush=lambda: None)

    def answer(db, tenant, ref, **kwargs):
        asked.append(kwargs)
        return free

    monkeypatch.setattr(
        link, "lock_service", stand_in(link.lock_service, lambda *a: None)
    )
    monkeypatch.setattr(link, "unpriced", stand_in(link.unpriced, lambda *a: False))
    monkeypatch.setattr(
        link, "service_access", stand_in(link.service_access, lambda *a: (off, 1))
    )
    monkeypatch.setattr(link, "mark_of", stand_in(link.mark_of, lambda *a: held[0]))
    monkeypatch.setattr(link, "_mark", new_mark)
    monkeypatch.setattr(link, "free_from", answer)
    monkeypatch.setattr(
        link, "company_day", lambda db, t, at: at.astimezone(LAGOS).date()
    )
    monkeypatch.setattr(
        link,
        "resolve",
        lambda db, spec, **k: 3 if spec is link.NOTICE_DAYS else 14,
    )
    monkeypatch.setattr(
        link,
        "followers",
        lambda on: (lambda *a: said.append(a[3]),) if warn else (),
    )
    monkeypatch.setattr(
        link, "send", stand_in(link.send, lambda *a, **k: sent.append(k["active"]))
    )
    done = link._catch_up_one(db, TENANT, REF, "v1", now)
    return SimpleNamespace(done=done, sent=sent, said=said, asked=asked, mark=held[0])


def _mark(now, *, stops_on=None, told_already=False, created=None):
    return SimpleNamespace(
        told=told_already,
        stops_on=stops_on,
        seen_at=now - timedelta(minutes=5),
        created_at=created or now,
    )


def test_not_told_gets_a_notice_and_no_stop(monkeypatch) -> None:
    now = _at(10, 0, 20)
    run = _run(monkeypatch, _mark(now), now=now)
    assert (run.done, run.sent, run.said) == ("warned", [], [date(2027, 1, 13)])


def test_the_named_day_is_the_companys_day(monkeypatch) -> None:
    now = _at(9, 23, 30)  # already the 10th in Lagos
    run = _run(monkeypatch, _mark(now), now=now)
    assert run.mark.stops_on == date(2027, 1, 13)


def test_an_unsent_notice_is_given_again_on_its_day(monkeypatch) -> None:
    now = _at(13, 0, 20)
    run = _run(monkeypatch, _mark(now, stops_on=date(2027, 1, 13)), now=now)
    assert (run.done, run.said) == ("warned", [date(2027, 1, 16)])


def test_it_waits_until_the_free_moment(monkeypatch) -> None:
    now = _at(13, 8)
    mark = _mark(now, stops_on=date(2027, 1, 13), created=_at(10))
    run = _run(monkeypatch, mark, now=now, free=_at(13, 9))
    assert (run.done, run.sent, run.said) == ("waiting", [], [])
    assert run.asked[0]["since"] == _at(10)


def test_free_now_stops(monkeypatch) -> None:
    now = _at(13, 9)
    run = _run(monkeypatch, _mark(now), now=now, free=_at(13, 9))
    assert (run.done, run.sent, run.mark.told) == ("stopped", [True], True)


def test_after_stops_were_off_the_old_warning_does_not_count(monkeypatch) -> None:
    now = _at(20)
    stale = _mark(now, stops_on=date(2027, 1, 12), created=_at(9))
    stale.seen_at = _at(12)
    run = _run(monkeypatch, stale, now=now, free=_at(8))
    assert (run.done, run.sent, run.asked) == ("warned", [], [])
    # one mark, a new row: its own time says when the notice began
    assert run.mark is not stale and stale.created_at == _at(9)


def test_after_a_restore_the_day_of_the_stop_only_warns(monkeypatch) -> None:
    """The confirm emptied `seen_at` (D-1627): the day is reached and the old
    notice would be free, yet nobody is stopped; the money read back then ends
    the wait."""
    now = _at(13, 9)
    mark = _mark(now, stops_on=date(2027, 1, 13), created=_at(10))
    mark.seen_at = None
    run = _run(monkeypatch, mark, now=now, free=_at(13))
    assert (run.done, run.sent, run.said) == ("warned", [], [date(2027, 1, 16)])
    paid = _run(monkeypatch, run.mark, now=now, off=False, free=_at(13))
    assert (paid.done, paid.sent) == ("paid", [])


def test_without_messages_a_running_service_stays_on(monkeypatch) -> None:
    run = _run(monkeypatch, None, now=_at(10), warn=False)
    assert (run.done, run.sent) == ("nobody_to_warn", [])


@pytest.mark.parametrize(
    ("off", "already", "done"), [(False, False, "paid"), (True, True, "told")]
)
def test_paid_in_between_and_a_second_run_send_nothing(
    monkeypatch, off, already, done
) -> None:
    """Both runs ask under the service's lock: the second finds it told."""
    now = _at(13)
    mark = _mark(now, told_already=already)
    run = _run(monkeypatch, mark, now=now, off=off, free=_at(1))
    assert (run.done, run.sent, run.said) == (done, [], [])


def test_fourteen_days_is_the_start_value() -> None:
    assert link.UNREACHED_STOP_DAYS.default == 14
    assert link.UNREACHED_STOP_DAYS.min_value == 0


@pytest.mark.parametrize(("state", "stops"), [("failed", True), ("", False)])
def test_a_bounce_nobody_could_be_told_of(monkeypatch, state, stops) -> None:
    from dotmac_subscriptions.rows import NOBODY_REACHED

    row = SimpleNamespace(
        bounce_asked_at=_at(1),
        bounce_decided_at=None,
        bounce_told_at=None,
        contract_line_key=uuid.uuid4(),
        number=2,
    )
    contract = SimpleNamespace(customer_id=None, service_number="S", description="")
    monkeypatch.setattr(
        stop_warnings,
        "raise_notice",
        stand_in(stop_warnings.raise_notice, lambda *a, **k: 0),
    )
    monkeypatch.setattr(
        stop_warnings,
        "notice_state",
        stand_in(stop_warnings.notice_state, lambda *a: state),
    )
    monkeypatch.setattr(
        stop_warnings,
        "_not_reached",
        stand_in(stop_warnings._not_reached, lambda *a: None),
    )
    monkeypatch.setattr(stop_warnings, "resolve_value", lambda *a, **k: 14)
    monkeypatch.setattr(
        stop_warnings,
        "notice_unreached_since",
        stand_in(
            stop_warnings.notice_unreached_since,
            lambda *a: _at(1) if state == "failed" else None,
        ),
    )
    found = stop_warnings.tell_bounced_stop(
        None, TENANT, contract, row, date(2027, 1, 20), _at(15)
    )
    assert (found == NOBODY_REACHED) is stops
    assert stops or found is None


@pytest.mark.parametrize(
    ("since", "bounced", "now_free"),
    [
        (None, False, True),  # the ordinary stop, at once
        (_at(9), False, False),  # stops were off: a notice first
        (None, True, False),  # money went back: a notice first
    ],
)
def test_without_warning_is_only_the_ordinary_stop(
    monkeypatch, since, bounced, now_free
) -> None:
    before = SimpleNamespace(
        bounce_asked_at=_at(1) if bounced else None,
        bounce_told_at=None,
        end_told_key=None,
        number=1,
    )
    newest = SimpleNamespace(bounce_decided_at=None, contract_version_id=None)
    contract = SimpleNamespace(tenant_id=TENANT)
    db = SimpleNamespace(
        get=lambda *a: contract,
        scalars=lambda query: _Rows([uuid.uuid4()]),
    )
    monkeypatch.setattr(answer, "resolve", lambda *a, **k: 3)
    monkeypatch.setattr(
        answer, "_asked", stand_in(answer._asked, lambda *a: [before, newest])
    )
    monkeypatch.setattr(
        answer,
        "line_state",
        stand_in(answer.line_state, lambda *a: SimpleNamespace(state="waiting")),
    )
    monkeypatch.setattr(answer, "_line", stand_in(answer._line, lambda *a: None))
    monkeypatch.setattr(
        answer,
        "stops_without_warning",
        stand_in(answer.stops_without_warning, lambda *a: True),
    )
    found = answer.TOLD.free_from(
        db,
        TENANT,
        REF,
        stops_on=None,
        since=since,
        days=3,
        unreached_days=0,
        now=_at(10),
    )
    assert found == (_at(10) if now_free else None)


@pytest.mark.parametrize(
    ("mark", "column", "without"),
    [("here", True, True), ("here", False, False), ("there", True, False)],
)
def test_without_warning_stands_on_the_switch_of_this_database(
    monkeypatch, mark, column, without
) -> None:
    row = SimpleNamespace(database_mark=mark, without_warning=column)
    db = SimpleNamespace(info={}, scalar=lambda query: row)
    monkeypatch.setattr(charging_switch, "_here", lambda db: "here")
    monkeypatch.setattr(charging_switch, "outside_paused", lambda db: False)
    monkeypatch.setattr(
        charging_switch,
        "reaches_real_people",
        stand_in(charging_switch.reaches_real_people, lambda *a: None),
    )
    assert charging_switch.stops_without_warning(db, TENANT) is without


@pytest.mark.parametrize(("paused", "live"), [(True, None), (False, "a connection")])
def test_a_shut_switch_warns_whatever_it_chose(monkeypatch, paused, live) -> None:
    row = SimpleNamespace(database_mark="here", without_warning=True)
    db = SimpleNamespace(info={}, scalar=lambda query: row, flush=lambda: None)
    monkeypatch.setattr(charging_switch, "_here", lambda db: "here")
    monkeypatch.setattr(charging_switch, "outside_paused", lambda db: paused)
    monkeypatch.setattr(
        charging_switch,
        "reaches_real_people",
        stand_in(charging_switch.reaches_real_people, lambda *a: live),
    )
    assert charging_switch.stops_without_warning(db, TENANT) is False
    assert charging_switch.charging_is_on_here(db, TENANT) is False
    # turning stops off takes the choice back also while it is shut
    charging_switch.say_without_warning(db, TENANT, False)
    assert row.without_warning is False


def test_the_three_answers_and_the_two_of_the_later_press() -> None:
    assert [a.value for a in charging_switch.StopUnpaid] == [
        "yes",
        "yes_without_warning",
        "no",
    ]
    (asked, _why) = stop_presses.STOPS_ON.ask
    assert [value for value, _ in asked.options] == ["yes", "yes_without_warning"]
    assert not asked.default


def _road(declared):
    road = object.__new__(record_kind._Action)
    road.said, road.key_type = declared, uuid.UUID
    return road


@pytest.mark.parametrize(
    ("declared", "values"),
    [(stop_presses.STOPS_ON, {"stop_unpaid": "yes", "because": "w"})],
)
def test_both_later_presses_answer_with_the_switch(monkeypatch, declared, values):
    """An action on the list returns a record's id (D-1559), by the list's road."""
    switch = uuid.uuid4()
    monkeypatch.setattr(
        stop_presses,
        "pressed_switch",
        stand_in(stop_presses.pressed_switch, lambda *a: switch),
    )
    monkeypatch.setattr(
        stop_presses,
        "choose_stops",
        stand_in(stop_presses.choose_stops, lambda *a, **k: None),
    )
    monkeypatch.setattr(
        stop_presses,
        "refuse_blocked",
        stand_in(stop_presses.refuse_blocked, lambda *a: None),
    )
    monkeypatch.setattr(
        stop_presses,
        "say_without_warning",
        stand_in(stop_presses.say_without_warning, lambda *a: None),
    )
    road = _road(declared)
    ctx = SimpleNamespace(
        db=SimpleNamespace(info={}, begin_nested=nullcontext), tenant_id=TENANT
    )
    assert road.run_on_list(ctx, "", values, "") == str(switch)
    monkeypatch.setattr(
        stop_presses,
        "pressed_switch",
        stand_in(stop_presses.pressed_switch, lambda *a: None),
    )
    with pytest.raises(ActionRefused):
        road.run_on_list(ctx, "", values, "")


def test_stops_on_is_refused_with_the_blockers_own_words(monkeypatch) -> None:
    def blocked(*a):
        raise ConflictError("The message can't be sent.", code="blocked")

    written: list = []
    monkeypatch.setattr(
        stop_presses,
        "pressed_switch",
        stand_in(stop_presses.pressed_switch, lambda *a: uuid.uuid4()),
    )
    monkeypatch.setattr(
        stop_presses,
        "choose_stops",
        stand_in(stop_presses.choose_stops, lambda *a, **k: None),
    )
    monkeypatch.setattr(stop_presses, "refuse_blocked", blocked)
    monkeypatch.setattr(
        stop_presses,
        "say_without_warning",
        stand_in(stop_presses.say_without_warning, lambda *a: written.append(1)),
    )
    db = SimpleNamespace(info={}, begin_nested=nullcontext)
    with pytest.raises(SaidRefusal):
        stop_presses._on(
            SimpleNamespace(db=db, tenant_id=TENANT),
            {"stop_unpaid": "yes", "because": "w"},
        )
    assert written == []


def _unpaid(monkeypatch, mark, *, free):
    """Money says a service is unpaid: what goes out, and the mark left."""
    sent: list = []
    held = [mark]

    def new_mark(db, tenant, ref):
        if held[0] is None:
            held[0] = SimpleNamespace(
                told=False, stops_on=None, seen_at=None, created_at=None
            )
        return held[0]

    monkeypatch.setattr(
        link, "reaches_real_people", stand_in(link.reaches_real_people, lambda *a: None)
    )
    monkeypatch.setattr(link, "unpriced", stand_in(link.unpriced, lambda *a: False))
    monkeypatch.setattr(link, "_database_now", lambda db: _at(10))
    monkeypatch.setattr(link, "mark_of", stand_in(link.mark_of, lambda *a: held[0]))
    monkeypatch.setattr(link, "_mark", new_mark)
    monkeypatch.setattr(link, "_free", stand_in(link._free, lambda *a, **k: free))
    monkeypatch.setattr(
        link, "send", stand_in(link.send, lambda db, t, **said: sent.append(said))
    )
    ctx = SimpleNamespace(db=SimpleNamespace(flush=lambda: None), tenant_id=TENANT)
    link.on_unpaid(ctx, service_reference=REF)
    return sent, held[0]


@pytest.mark.parametrize(
    ("free", "stops"),
    [
        (_at(9), True),  # told in time
        (_at(10), True),  # not on: nobody is owed a notice
        (_at(11), False),  # free later
        (None, False),  # not told
    ],
)
def test_unpaid_stops_at_once_only_where_the_customer_was_told(
    monkeypatch, free, stops
) -> None:
    sent, mark = _unpaid(monkeypatch, None, free=free)
    assert (len(sent), mark.told) == (int(stops), stops)


def test_unpaid_with_an_interrupted_notice_is_left_to_the_run(monkeypatch) -> None:
    mark = _mark(_at(10), stops_on=date(2027, 1, 9), created=_at(6))
    mark.seen_at = _at(7)
    sent, left = _unpaid(monkeypatch, mark, free=_at(1))
    assert (sent, left.told, left.seen_at) == ([], False, _at(7))


def _keep(monkeypatch, row, *, ends_at, day: date, state: str = ""):
    contract = uuid.uuid4()
    monkeypatch.setattr(
        stop_warnings,
        "settings_display",
        lambda *a: SimpleNamespace(timezone=LAGOS),
    )
    monkeypatch.setattr(
        stop_warnings, "_asked", stand_in(stop_warnings._asked, lambda *a: [row])
    )
    monkeypatch.setattr(
        stop_warnings,
        "line_state",
        stand_in(
            stop_warnings.line_state,
            lambda *a: SimpleNamespace(state="paid", ends_at=ends_at),
        ),
    )
    monkeypatch.setattr(
        stop_warnings,
        "notice_state",
        stand_in(stop_warnings.notice_state, lambda *a: state),
    )
    db = SimpleNamespace(execute=lambda query: _Rows([(contract, uuid.uuid4())]))
    stop_warnings._keep_told(db, TENANT, ((contract, day),), "new")
    return row


def _period(key=None, on=None, moved: int = 0):
    return SimpleNamespace(end_told_key=key, end_told_on=on, moved_days=moved)


def test_the_warning_is_kept_with_the_day_it_named(monkeypatch) -> None:
    row = _keep(monkeypatch, _period(), ends_at=_at(10), day=date(2027, 1, 10))
    assert (row.end_told_key, row.end_told_on) == ("new", date(2027, 1, 10))


def test_a_line_ending_later_than_the_day_named_is_not_told(monkeypatch) -> None:
    row = _keep(monkeypatch, _period(), ends_at=_at(20), day=date(2027, 1, 10))
    assert (row.end_told_key, row.end_told_on) == (None, None)


def test_a_later_message_about_another_service_moves_no_first_day(monkeypatch) -> None:
    """A is paid until 7 January and B until 9 January: A keeps what it was told."""
    told_a = _period("a", date(2027, 1, 7))
    row = _keep(monkeypatch, told_a, ends_at=_at(7), day=date(2027, 1, 7))
    assert (row.end_told_key, row.end_told_on) == ("a", date(2027, 1, 7))


def test_a_warning_about_another_day_is_replaced(monkeypatch) -> None:
    moved = _period("old", date(2027, 1, 10), moved=31)
    row = _keep(monkeypatch, moved, ends_at=_at(10), day=date(2027, 2, 10))
    assert (row.end_told_key, row.end_told_on) == ("new", date(2027, 2, 10))


@pytest.mark.parametrize(("moved", "counts"), [(0, True), (31, False)])
def test_a_pause_after_the_warning_needs_a_new_one(monkeypatch, moved, counts) -> None:
    """Warned about 10 January; paused since, the paid time ends on 10 February."""
    before = SimpleNamespace(
        bounce_asked_at=None,
        bounce_told_at=None,
        end_told_key="k",
        end_told_on=date(2027, 1, 10),
        moved_days=moved,
        number=1,
    )
    newest = SimpleNamespace(bounce_decided_at=None, contract_version_id=None)
    db = SimpleNamespace(
        get=lambda *a: SimpleNamespace(tenant_id=TENANT),
        scalars=lambda query: _Rows([uuid.uuid4()]),
    )
    monkeypatch.setattr(answer, "resolve", lambda *a, **k: 3)
    monkeypatch.setattr(
        answer, "_asked", stand_in(answer._asked, lambda *a: [before, newest])
    )
    monkeypatch.setattr(
        answer,
        "line_state",
        lambda db, t, row: SimpleNamespace(state="waiting", ends_at=_at(10)),
    )
    monkeypatch.setattr(answer, "_line", stand_in(answer._line, lambda *a: None))
    monkeypatch.setattr(
        answer, "settings_display", lambda *a: SimpleNamespace(timezone=LAGOS)
    )
    monkeypatch.setattr(
        answer,
        "stops_without_warning",
        stand_in(answer.stops_without_warning, lambda *a: False),
    )
    monkeypatch.setattr(answer, "_handed", stand_in(answer._handed, lambda *a: _at(7)))
    found = answer.TOLD.free_from(
        db,
        TENANT,
        REF,
        stops_on=None,
        since=None,
        days=3,
        unreached_days=0,
        now=_at(12),
    )
    assert found == (_at(10) if counts else None)


def test_two_services_with_one_handed_over_stop_neither(monkeypatch) -> None:
    db = _service(monkeypatch, state="accepted", handed=_at(1))
    second = SimpleNamespace(id=uuid.uuid4(), status=ServiceStatus.ACTIVE)
    first = db.rows[0]
    db.rows.append(second)
    monkeypatch.setattr(
        told,
        "notice_state",
        lambda db, t, code, key: "accepted" if str(first.id) in key else "",
    )
    assert _free(db, _at(30)) is None


@pytest.mark.parametrize(("why", "lines"), [("it is switched off.", 1), (None, 0)])
def test_a_stop_message_that_cannot_go_is_said(monkeypatch, why, lines) -> None:
    blocker = SimpleNamespace(about_stop_messages=True, why_not=lambda *a: why)
    other = SimpleNamespace(why_not=lambda *a: "something else")
    monkeypatch.setattr(
        service_stops,
        "active_contributions",
        lambda point: [SimpleNamespace(target=blocker), SimpleNamespace(target=other)],
    )
    monkeypatch.setattr(service_stops, "say_missing", lambda point: ())
    monkeypatch.setattr(service_stops, "link_on", lambda *a: True)
    monkeypatch.setattr(service_stops, "followers", lambda on: (lambda *a: None,))
    monkeypatch.setattr(
        service_stops,
        "untold",
        stand_in(service_stops.untold, lambda *a: (12, date(2027, 1, 3))),
    )
    ctx = SimpleNamespace(db=None, tenant_id=TENANT)
    found = service_stops._nothing_stops(ctx, service_stops.MINE, lambda _: True, None)
    assert len(found) == lines
    assert not found or found[0].title.endswith("not stopped: it is switched off.")


@pytest.mark.parametrize(("day", "sent"), [("2027-01-13", False), ("2027-01-14", True)])
def test_the_old_notice_does_not_go_out_on_the_day_it_names(
    monkeypatch, day, sent
) -> None:
    class _Now(datetime):
        @classmethod
        def now(cls, tz=None):
            return _at(13, 9)

    row = SimpleNamespace(tenant_id=TENANT, subscription_id=uuid.uuid4())
    facts = SimpleNamespace(unpaid_version=1, stops_shut=False)
    monkeypatch.setattr(notices, "datetime", _Now)
    monkeypatch.setattr(
        notices.ports,
        "subscriptions",
        lambda: SimpleNamespace(facts=lambda *a: facts),
    )
    monkeypatch.setattr(notices, "link_on", lambda *a: True)
    monkeypatch.setattr(
        notices, "settings_display", lambda *a: SimpleNamespace(timezone=LAGOS)
    )
    monkeypatch.setattr(notices, "will_be_stopped", lambda *a: True)
    db = SimpleNamespace(get=lambda *a: row)
    found = notices._still_unpaid(db, TENANT, f"stops_on:{uuid.uuid4()}:{day}")
    assert (found is None) is sent


def _stops_off(monkeypatch) -> list:
    """Turning off where charging was never set up: what was chosen."""
    chosen: list = []
    monkeypatch.setattr(
        stop_presses,
        "pressed_switch",
        stand_in(stop_presses.pressed_switch, lambda *a: None),
    )
    monkeypatch.setattr(
        stop_presses,
        "choose_stops",
        lambda db, t, *, stop, why: chosen.append((stop, why)),
    )
    monkeypatch.setattr(
        stop_presses,
        "say_without_warning",
        stand_in(stop_presses.say_without_warning, lambda *a: None),
    )
    return chosen


def test_stops_are_turned_off_where_charging_was_never_set_up(
    monkeypatch, db, tenant_row
) -> None:
    chosen = _stops_off(monkeypatch)
    road = _road(stop_presses.STOPS_OFF)
    target = ActionTarget(
        kind="charging_switch",
        record_id=None,
        version=None,
        current=None,
        right=charging_switch.STOP,
        action=ActionSpec(
            "stops_off",
            stop_presses.STOPS_OFF.label,
            charging_switch.STOP,
            lambda ctx, record_id, values, version: road.run_on_list(
                ctx, record_id, values, version
            ),
            on="list",
            fields=(ActionField("because", LocalizedText("t.why", "Why")),),
        ),
    )
    ctx = ListContext(
        db=db,
        tenant_id=tenant_row.id,
        actor="alice",
        actor_id="alice",
        now=datetime.now(UTC),
        permissions=frozenset({charging_switch.STOP}),
        audience=STAFF,
    )
    first = run_target(ctx, target, {"because": "w"}, key="k")
    again = run_target(ctx, target, {"because": "w"}, key="k")
    assert (first.record_id, again.replayed) == (None, True)
    assert chosen == [(False, "w")]


@pytest.mark.parametrize("extra", [{}, {"on": "list", "how": ActionKind.HARD}])
def test_opens_false_is_for_an_action_of_the_list_without_how(extra) -> None:
    with pytest.raises(ListSpecError):
        record_kind.action(
            "a",
            LocalizedText("t.a", "A"),
            "p",
            lambda *a: None,
            opens=False,
            **extra,
        )


@pytest.mark.parametrize(("opens", "made"), [(False, uuid.uuid4()), (True, None)])
def test_an_id_only_where_a_record_opens(opens, made) -> None:
    declared = record_kind.action(
        "a",
        LocalizedText("t.a", "A"),
        "p",
        lambda *a: made,
        on="list",
        opens=opens,
    )
    ctx = SimpleNamespace(db=SimpleNamespace(info={}), tenant_id=TENANT)
    with pytest.raises(RuntimeError):
        _road(declared).run_on_list(ctx, "", {}, "")


def test_stops_on_is_shown_first_and_then_saved(monkeypatch) -> None:
    """The page's road (D-1574): without `confirm_worked` it never saved."""
    chosen: list = []
    figure = ["12"]
    monkeypatch.setattr(
        stop_presses,
        "pressed_switch",
        stand_in(stop_presses.pressed_switch, lambda *a: uuid.uuid4()),
    )
    monkeypatch.setattr(
        stop_presses,
        "choose_stops",
        stand_in(stop_presses.choose_stops, lambda *a, **k: chosen.append(k["stop"])),
    )
    monkeypatch.setattr(
        stop_presses,
        "refuse_blocked",
        stand_in(stop_presses.refuse_blocked, lambda *a: None),
    )
    monkeypatch.setattr(
        stop_presses,
        "say_without_warning",
        stand_in(stop_presses.say_without_warning, lambda *a: None),
    )
    monkeypatch.setattr(action_preview, "purpose_key", lambda _: b"k")
    monkeypatch.setattr(
        action_preview,
        "work_out",
        lambda *a: Worked(columns=("What",), rows=((figure[0],),)),
    )
    ctx = SimpleNamespace(
        db=SimpleNamespace(info={}, begin_nested=nullcontext),
        tenant_id=TENANT,
        actor_id="alice",
    )
    values = {"stop_unpaid": "yes", "because": "w"}

    def press(seal: str) -> None:
        with (
            action_preview.asking(seal),
            action_preview.calculated(ctx, "stops_on", "", values, None),
        ):
            _road(stop_presses.STOPS_ON).run_on_list(ctx, "", values, "")

    with pytest.raises(action_preview.PreviewAsked) as first:
        press("")
    assert chosen == []
    seal = first.value.preview.seal
    figure[0] = "13"
    with pytest.raises(action_preview.PreviewAsked) as other:
        press(seal)
    assert other.value.differs and chosen == []
    press(other.value.preview.seal)
    assert chosen == [True]


@pytest.mark.parametrize(
    ("off", "lines"),
    [("subscriptions.prepaid_ends", 0), ("services.stops_on", 1)],
)
def test_the_line_says_not_stopped_only_where_that_is_true(
    monkeypatch, off, lines
) -> None:
    """With only "ends soon" switched off the run's own notice still goes and the
    service is stopped: only the message of that notice counts (D-1585)."""

    def cannot_send(db, tenant, notice):
        return "it is switched off" if notice.code == off else None

    monkeypatch.setattr(notices, "cannot_send", cannot_send)
    monkeypatch.setattr(stop_warnings, "cannot_send", cannot_send)
    monkeypatch.setattr(notices, "link_on", lambda *a: True)
    monkeypatch.setattr(
        service_stops,
        "active_contributions",
        lambda point: [
            SimpleNamespace(target=stop_warnings.STOP_MESSAGE_CAN_GO),
            SimpleNamespace(target=notices._StopMessageCanGo()),
        ],
    )
    monkeypatch.setattr(service_stops, "say_missing", lambda point: ())
    monkeypatch.setattr(service_stops, "link_on", lambda *a: True)
    monkeypatch.setattr(service_stops, "followers", lambda on: (lambda *a: None,))
    monkeypatch.setattr(
        service_stops,
        "untold",
        stand_in(service_stops.untold, lambda *a: (12, date(2027, 1, 3))),
    )
    ctx = SimpleNamespace(db=None, tenant_id=TENANT)
    found = service_stops._nothing_stops(ctx, service_stops.MINE, lambda _: True, None)
    assert len(found) == lines


# access's cases of the form (3, 4, 5, 7 and 8)


def test_each_press_about_stops_asks_its_own_right() -> None:
    """The kernel asks an action's right on every road."""
    record = charging_switch.ChargingSwitch.__kind__.lifecycle.actions
    rights = {one.code: one.right for one in record}
    assert (rights["switch_on"], rights["switch_off"]) == (
        charging_switch.SWITCH,
        charging_switch.STOP,
    )
    assert (stop_presses.STOPS_ON.rights, stop_presses.STOPS_OFF.rights) == (
        charging_switch.SWITCH,
        charging_switch.STOP,
    )


def test_without_warning_is_refused_where_no_switch_is_on(monkeypatch) -> None:
    chosen: list = []
    monkeypatch.setattr(
        stop_presses,
        "pressed_switch",
        stand_in(stop_presses.pressed_switch, lambda *a: uuid.uuid4()),
    )
    monkeypatch.setattr(
        stop_presses,
        "charging_is_on_here",
        stand_in(stop_presses.charging_is_on_here, lambda *a: False),
    )
    monkeypatch.setattr(
        stop_presses,
        "choose_stops",
        stand_in(stop_presses.choose_stops, lambda *a, **k: chosen.append(1)),
    )
    ctx = SimpleNamespace(db=SimpleNamespace(info={}), tenant_id=TENANT)
    with pytest.raises(ActionRefused):
        stop_presses._on(ctx, {"stop_unpaid": "yes_without_warning", "because": "w"})
    assert chosen == []


def test_a_new_switch_with_yes_warns_again(monkeypatch) -> None:
    session = SimpleNamespace(info={})
    monkeypatch.setattr(charging_switch, "object_session", lambda r: session)
    monkeypatch.setattr(
        charging_switch,
        "missing_details",
        stand_in(charging_switch.missing_details, lambda *a: ""),
    )
    monkeypatch.setattr(
        charging_switch,
        "_switched_on",
        stand_in(charging_switch._switched_on, lambda *a: None),
    )
    monkeypatch.setattr(charging_switch, "outside_paused", lambda db: False)
    monkeypatch.setattr(
        charging_switch,
        "reaches_real_people",
        stand_in(charging_switch.reaches_real_people, lambda *a: None),
    )
    monkeypatch.setattr(charging_switch, "active_contributions", lambda point: [])
    monkeypatch.setattr(
        charging_switch,
        "choose_stops",
        stand_in(charging_switch.choose_stops, lambda *a, **k: None),
    )
    monkeypatch.setattr(charging_switch, "_here", lambda db: "here")
    record = SimpleNamespace(tenant_id=TENANT, why="w", without_warning=True)
    act = SimpleNamespace(values={"stop_unpaid": "yes"})
    charging_switch.only_one(None, record, act, None)
    assert record.without_warning is False


def test_turning_stops_off_takes_without_warning_back(monkeypatch) -> None:
    row = SimpleNamespace(database_mark="here", without_warning=True)
    db = SimpleNamespace(scalar=lambda query: row, flush=lambda: None)
    monkeypatch.setattr(charging_switch, "_here", lambda db: "here")
    monkeypatch.setattr(
        stop_presses,
        "choose_stops",
        stand_in(stop_presses.choose_stops, lambda *a, **k: None),
    )
    stop_presses._off(SimpleNamespace(db=db, tenant_id=TENANT), {"because": "w"})
    assert row.without_warning is False


def test_a_stored_zero_of_warning_days_reads_as_three(db, tenant_row) -> None:
    spec = subscription_settings.PREPAID_WARN_DAYS
    db.add(
        DomainSetting(
            tenant_id=tenant_row.id,
            scope_kind="tenant",
            domain=spec.domain,
            key=spec.key,
            value_type="integer",
            value_text="0",
        )
    )
    db.flush()
    assert resolve(db, spec, tenant_id=tenant_row.id) == 3
