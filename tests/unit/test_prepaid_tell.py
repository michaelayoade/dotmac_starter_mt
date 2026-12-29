"""What a prepaid customer is told before and after a renewal day. Written, not
run."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions.settings import PREPAID_AFTER_DAYS, PREPAID_WARN_DAYS
from dotmac_subscriptions.stop_warnings import (
    PREPAID_ENDS,
    PREPAID_RENEWED,
    PREPAID_STOPPED,
)
from dotmac_subscriptions.with_notices import module_with_notices
from dotmac_template_studio import NoticeType


def _money(value: int) -> Money:
    return Money.of(value, currency("NGN"))


def test_both_messages_start_off_and_are_checked_before_sending() -> None:
    assert PREPAID_WARN_DAYS.default == 3 and PREPAID_AFTER_DAYS.default == 0
    for notice in (PREPAID_ENDS, PREPAID_STOPPED, PREPAID_RENEWED):
        assert notice.must_check and notice.still_valid is not None
    assert "tell_prepaid_after" in {job.code for job in module_with_notices.jobs}


def test_a_prepaid_customer_is_never_told_they_owe() -> None:
    given = [one.entry for one in module_with_notices.contributions]
    notices = {
        one.code: one
        for one in given
        if isinstance(one, NoticeType) and "prepaid_" in one.code
    }
    assert {PREPAID_ENDS.code, PREPAID_STOPPED.code, PREPAID_RENEWED.code} <= set(
        notices
    )
    written = [
        one for one in given if isinstance(one, MessageText) and one.code in notices
    ]
    assert {one.code for one in written} == set(notices)
    texts = [f"{one.subject} {one.body}" for one in written]
    texts += [" ".join((one.label, *one.sample.values())) for one in notices.values()]
    owing = re.compile(
        r"\b(owe[sd]?|owing|(in)?debt\w*|overdue|unpaid|arrears|outstanding)\b",
        re.IGNORECASE,
    )
    assert [text for text in texts if owing.search(text)] == []


def _ahead(have: int, *items: tuple[str, int, int, bool]) -> Any:
    """``(service, day of 2027-02 or 0 while it waits, total, keeps it on)``."""
    from dotmac_subscriptions.renewal_reads import NOW, Ahead, Item

    listed = tuple(
        Item(name, date(2027, 2, day) if day else NOW, Decimal(total), first)
        for name, day, total, first in items
    )
    return Ahead(_money(have), listed, frozenset())


def _add(played: Any, *names: str) -> Decimal:
    said = played.to_add(lambda one: one.contract_id in names)
    assert said is not None
    return said.amount


def test_one_amount_brings_back_what_stopped_and_keeps_what_falls_due() -> None:
    two = (("a", 0, 5000, True), ("b", 1, 10000, True))
    assert _add(_ahead(0, *two), "a", "b") == 15000
    assert _add(_ahead(4000, *two), "a", "b") == 11000
    assert _add(_ahead(15000, *two), "a", "b") == 0
    # said for one of them, what money pays first still has to be added with it
    assert _add(_ahead(0, *two), "b") == 15000


def test_three_services_on_different_days_and_too_little_money() -> None:
    three = (("a", 0, 10000, True), ("b", 0, 10000, True), ("c", 3, 7000, True))
    played = _ahead(8000, *three)
    assert _add(played, "a", "b", "c") == 19000
    paid, left = played.covered(Decimal(18000))
    assert [one.contract_id for one in paid] == ["a", "c"]
    assert left == 1000


def test_a_given_up_charge_counts_only_where_the_money_would_pay_it() -> None:
    given_up = ("x", 0, 50000, True)
    wanted = ("b", 1, 10000, True)
    assert _add(_ahead(8000, given_up, wanted), "b") == 2000
    small = ("x", 0, 5000, True)
    assert _add(_ahead(8000, small, wanted), "b") == 7000


def test_an_extra_waits_behind_what_keeps_a_service_on() -> None:
    played = _ahead(3000, ("a", 0, 1000, False), ("b", 0, 5000, True))
    paid, _ = played.covered(Decimal(3000))
    assert paid == []
    assert _add(played, "a", "b") == 3000


def test_no_amount_where_one_of_theirs_cannot_be_said() -> None:
    from dotmac_subscriptions.renewal_reads import Ahead

    played = Ahead(_money(0), (), frozenset({"a"}))
    assert played.to_add(lambda one: one.contract_id == "a") is None
    assert played.to_add(lambda one: one.contract_id == "b") is not None


def test_money_just_added_withdraws_the_message(monkeypatch) -> None:
    from dotmac_money_flows import charging_switch
    from dotmac_subscriptions import stop_warnings

    monkeypatch.setattr(charging_switch, "PROVEN", True)  # the lock: its own cases

    service = SimpleNamespace(
        id="a", customer_id=None, service_number="SVC-1", description=None
    )
    monkeypatch.setattr(
        stop_warnings,
        "_renewing",
        stand_in(stop_warnings._renewing, lambda *a: [service]),
    )
    monkeypatch.setattr(
        stop_warnings,
        "never_stopped_for_money",
        stand_in(stop_warnings.never_stopped_for_money, lambda *a: False),
    )
    _in_utc(monkeypatch)
    key = f"prepaid:{uuid4()}:2027-02-01:-"
    played = _ahead(9000, ("a", 1, 10000, True))
    monkeypatch.setattr(
        stop_warnings, "ahead", stand_in(stop_warnings.ahead, lambda *a: played)
    )
    said = stop_warnings._played(
        None, None, datetime.now(UTC), uuid4(), None, date(2027, 2, 1)
    )
    assert said is not None and said.amount == "NGN 1,000.00"
    values = stop_warnings._warning(said)
    assert values is not None
    sent = f"{key}:{stop_warnings._warning_print(values)}"
    assert stop_warnings._paid_no_longer(None, None, sent) is None
    # a part payment in between: said anew, never the old amount
    played = _ahead(9500, ("a", 1, 10000, True))
    assert stop_warnings._paid_no_longer(None, None, sent) == (
        "what it says has changed"
    )
    played = _ahead(10000, ("a", 1, 10000, True))
    assert stop_warnings._paid_no_longer(None, None, sent) == ("paid, ended or covered")


def _in_utc(monkeypatch, *services: str) -> None:
    from dotmac_subscriptions import stop_warnings

    found = [
        SimpleNamespace(
            id=name, customer_id=None, service_number=name, description=None
        )
        for name in services or ("a",)
    ]
    monkeypatch.setattr(
        stop_warnings, "_renewing", stand_in(stop_warnings._renewing, lambda *a: found)
    )
    monkeypatch.setattr(
        stop_warnings,
        "never_stopped_for_money",
        stand_in(stop_warnings.never_stopped_for_money, lambda *a: False),
    )
    monkeypatch.setattr(
        stop_warnings, "settings_display", lambda *a: SimpleNamespace(timezone=UTC)
    )


def _said(monkeypatch, played: Any, *services: str) -> Any:
    from dotmac_subscriptions import stop_warnings

    _in_utc(monkeypatch, *services)
    monkeypatch.setattr(
        stop_warnings, "ahead", stand_in(stop_warnings.ahead, lambda *a: played)
    )
    return stop_warnings._played(
        None, None, datetime.now(UTC), uuid4(), None, date(2027, 2, 28)
    )


def test_an_extra_alone_being_short_warns_of_no_stop(monkeypatch) -> None:
    played = _ahead(500, ("a", 0, 1000, False), ("b", 1, 400, True))
    assert _said(monkeypatch, played, "a", "b") is None


def test_every_service_in_the_amount_is_named(monkeypatch) -> None:
    played = _ahead(0, ("a", 0, 5000, True), ("b", 1, 10000, True))
    said = _said(monkeypatch, played, "a", "b")
    assert said.amount == "NGN 15,000.00"
    assert said.services == (("a", None), ("b", date(2027, 2, 1)))


def test_an_extra_in_the_amount_is_named_with_its_service(monkeypatch) -> None:
    played = _ahead(0, ("a", 1, 10000, True), ("a", 1, 1000, False))
    said = _said(monkeypatch, played, "a")
    assert said.amount == "NGN 11,000.00"
    assert said.services == (("a with its extras", date(2027, 2, 1)),)


def test_used_days_set_to_be_paid_first_do_not_wait() -> None:
    from dotmac_subscriptions.renewal_reads import NOW, Ahead, Item

    used = Item("a", NOW, Decimal(3000), False, False)
    service = Item("b", NOW, Decimal(10000), True, False)
    played = Ahead(_money(0), (used, service), frozenset())
    assert _add(played, "b") == 13000


def test_a_coming_extra_waits_for_the_services_of_its_day_only() -> None:
    played = _ahead(1000, ("a", 1, 1000, False), ("b", 2, 5000, True))
    paid, _ = played.covered(Decimal(1000))
    assert [one.contract_id for one in paid] == ["a"]


def test_each_service_is_named_with_its_own_day() -> None:
    from dotmac_subscriptions.stop_warnings import _listed

    said = _listed((("SVC-1", date(2027, 3, 1)), ("SVC-2", None)))
    assert said == "SVC-1, paid until 01 March 2027; SVC-2, waiting for money"


def _lines_of(monkeypatch, lines: dict[str, tuple[bool, str, date]]) -> Any:
    """``name: (add-on, state, paid until)`` of a service's lines."""
    from dotmac_subscriptions import renewal_reads

    keys = list(lines)
    db = SimpleNamespace(scalars=lambda said: SimpleNamespace(all=lambda: keys))
    version = SimpleNamespace(starts_at=datetime(2026, 1, 1, tzinfo=UTC), ends_at=None)
    monkeypatch.setattr(
        renewal_reads,
        "_versions",
        stand_in(renewal_reads._versions, lambda *a: [version]),
    )
    monkeypatch.setattr(renewal_reads, "_in_force", lambda held, moment: version)
    monkeypatch.setattr(renewal_reads, "company_day", lambda db, t, m: m.date())
    monkeypatch.setattr(
        renewal_reads,
        "_line",
        lambda db, tenant, version_id, key: SimpleNamespace(add_on=lines[key][0]),
    )
    monkeypatch.setattr(
        renewal_reads,
        "_asked",
        lambda db, tenant, key: [
            SimpleNamespace(key=key, contract_version_id=None, moved_days=0)
        ],
    )

    def state(db: Any, tenant: Any, row: Any) -> Any:
        _, held, until = lines[row.key]
        ends = datetime(until.year, until.month, until.day, 12, tzinfo=UTC)
        return SimpleNamespace(state=held, ends_at=ends)

    monkeypatch.setattr(renewal_reads, "line_state", state)
    found = renewal_reads.next_taken(db, uuid4(), SimpleNamespace(id=uuid4()))
    return None if found is None else (found[0], [row.key for row in found[1]])


def test_an_extra_with_its_own_day_never_speaks_for_the_service(monkeypatch) -> None:
    from dotmac_subscriptions.renewal_reads import NOW

    day, later = date(2027, 2, 1), date(2027, 2, 15)
    main = (False, "paid", day)
    waiting = {"main": main, "extra": (True, "waiting", later)}
    assert _lines_of(monkeypatch, waiting) == (day, ["main"])
    paid = {"main": (False, "paid", later), "extra": (True, "paid", day)}
    assert _lines_of(monkeypatch, paid) == (later, ["main"])
    same = {"main": main, "extra": (True, "paid", day)}
    assert _lines_of(monkeypatch, same) == (day, ["main", "extra"])
    stopped = {"main": (False, "waiting", day), "extra": (True, "paid", later)}
    assert _lines_of(monkeypatch, stopped) == (NOW, ["main"])
    assert _lines_of(monkeypatch, {"extra": (True, "waiting", day)}) is None


@pytest.mark.parametrize(("discounted", "rise"), [(True, False), (True, True)])
def test_the_coming_price_is_written_out_as_a_charge_with_an_announced_rise(
    monkeypatch, discounted: bool, rise: bool
) -> None:
    from dotmac_subscriptions import renewal_reads

    line = SimpleNamespace(**dict.fromkeys(renewal_reads._TERMS, None))
    line.unit_price, line.discount_amount = Decimal(10000), Decimal(1000)
    planned = SimpleNamespace(new_price=Decimal(12000), new_discount=Decimal(500))
    ends = datetime(2027, 2, 1, tzinfo=UTC)
    seen: list[Any] = []
    monkeypatch.setattr(
        renewal_reads, "_asked", stand_in(renewal_reads._asked, lambda *a: [])
    )
    monkeypatch.setattr(
        renewal_reads,
        "line_state",
        stand_in(
            renewal_reads.line_state,
            lambda *a: SimpleNamespace(state="paid", ends_at=ends),
        ),
    )
    monkeypatch.setattr(
        renewal_reads, "_versions", stand_in(renewal_reads._versions, lambda *a: [])
    )
    monkeypatch.setattr(
        renewal_reads,
        "_in_force",
        stand_in(renewal_reads._in_force, lambda *a: SimpleNamespace(id="v")),
    )
    monkeypatch.setattr(
        renewal_reads, "_line", stand_in(renewal_reads._line, lambda *a: line)
    )
    monkeypatch.setattr(renewal_reads, "company_day", lambda db, t, m: m.date())
    monkeypatch.setattr(
        renewal_reads,
        "_discounted",
        stand_in(renewal_reads._discounted, lambda *a: discounted),
    )
    monkeypatch.setattr(
        renewal_reads,
        "takes",
        stand_in(renewal_reads.takes, lambda *a: planned if rise else None),
    )
    monkeypatch.setattr(
        renewal_reads, "_charge", lambda c, v, terms, row: seen.append((terms, row))
    )
    last = SimpleNamespace(contract_line_key=uuid4(), moved_days=0, number=3)
    renewal_reads.coming_price(None, None, SimpleNamespace(id="c"), last)
    ((terms, row),) = seen
    assert terms.unit_price == (12000 if rise else 10000)
    assert terms.discount_amount == (500 if rise else 1000)
    assert line.unit_price == 10000, "the agreed terms are not written"
    assert (row.discounted, row.number, row.due_at) == (discounted, 4, ends)


def test_after_a_bounce_the_day_counts_from_the_stop_day(monkeypatch) -> None:
    from dotmac_subscriptions import stop_warnings

    contract = SimpleNamespace(id="a")
    start = datetime(2027, 2, 1, tzinfo=UTC)
    bounced = SimpleNamespace(
        contract_version_id="v", bounce_stop_on=date(2027, 2, 18), moved_days=0
    )
    asked = SimpleNamespace(
        contract_version_id="v",
        bounce_stop_on=None,
        period_index=None,
        moved_days=0,
    )
    states = {
        id(bounced): SimpleNamespace(state="paid", ends_at=start),
        id(asked): SimpleNamespace(state="waiting", ends_at=None),
    }
    db = SimpleNamespace(scalars=lambda said: SimpleNamespace(all=lambda: ["line"]))
    monkeypatch.setattr(
        stop_warnings,
        "_renewing",
        stand_in(stop_warnings._renewing, lambda *a: [contract]),
    )
    monkeypatch.setattr(
        stop_warnings,
        "_asked",
        stand_in(stop_warnings._asked, lambda *a: [bounced, asked]),
    )
    monkeypatch.setattr(
        stop_warnings, "_line", stand_in(stop_warnings._line, lambda *a: None)
    )
    monkeypatch.setattr(stop_warnings, "line_state", lambda d, t, row: states[id(row)])
    monkeypatch.setattr(
        stop_warnings, "settings_display", lambda *a: SimpleNamespace(timezone=UTC)
    )
    # the period began 18 days ago; the service stopped today
    found = stop_warnings._after_due(db, None, datetime(2027, 2, 19, tzinfo=UTC), 5)
    assert found == [(contract, date(2027, 2, 18), None)]
