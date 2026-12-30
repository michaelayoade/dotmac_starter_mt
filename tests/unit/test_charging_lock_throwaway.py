"""Charging, and every stop for non-payment with its warnings, works only in a
throwaway copy of the test kit, in a process that isn't production.

Not run: testing is off."""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from dotmac_kernel import app_keys, config
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import SaidRefusal
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging_switch, service_stops, stop_presses
from dotmac_money_flows import service_stops_link as link
from dotmac_service_changes import charged as moving
from dotmac_services import events, notices, ports
from dotmac_subscriptions import money, stop_warnings
from dotmac_usage_rating import jobs as extra_use
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
DAY = date(2027, 1, 1)
NOW = datetime(2027, 1, 5, 9, tzinfo=UTC)
KIT = "dotmac_test_clone_0123abcd_0123456789ab"


class Database:
    """What the lock asks a live connection: its own name."""

    def __init__(self, name: str | None) -> None:
        self.name = name
        self.info: dict[str, object] = {}

    def scalar(self, query: object) -> str | None:
        return self.name

    def flush(self) -> None:
        pass


@pytest.mark.parametrize(
    ("name", "throwaway"),
    [
        (KIT, True),
        (None, False),
        ("dotmac", False),
        ("dotmac_test", False),
        ("dotmac_test_clone_", False),
        ("dotmac_test_tmpl_0123abcd_0123456789abcdef", False),
        (f"{KIT}0", False),
        (f"{KIT}\n", False),
        (f"copy_of_{KIT}", False),
        (KIT.upper(), False),
    ],
)
def test_only_the_kits_own_copy_is_throwaway(name, throwaway) -> None:
    assert app_keys.throwaway_name(name) is throwaway
    assert charging_switch._in_throwaway_database(Database(name)) is throwaway


def test_no_answer_is_no() -> None:
    class Broken(Database):
        def scalar(self, query: object) -> str | None:
            raise RuntimeError("the server went away")

    assert charging_switch._in_throwaway_database(Broken(KIT)) is False
    # a database that has no such question
    other = Session(sa.create_engine("sqlite://"))
    assert charging_switch._in_throwaway_database(other) is False
    assert charging_switch._in_throwaway_database(None) is False  # type: ignore[arg-type]


# -- the roads ----------------------------------------------------------------

#: (ENVIRONMENT, the database's own name, the mark on the saved switch)
SHUT = {
    "production": ("production", "dotmac", "proven:here"),
    "production on a kit copy": ("production", KIT, "proven:here"),
    "unset": (None, KIT, "proven:here"),
    "misspelt": ("tset", KIT, "proven:here"),
    "test with an ordinary database": ("test", "dotmac", "test:here"),
    "a saved switch": ("production", "dotmac", "here"),
    "a switch saved in a test": (None, "dotmac", "test:here"),
}
OPEN = ("test", KIT, "test:here")
RESTORED = ("test", KIT, "test:there")


def _road(monkeypatch, word, name, mark) -> Database:
    """An installation with a switch saved as on, reaching nobody real."""
    monkeypatch.setattr(config.settings, "environment", word or "")
    monkeypatch.setattr(
        config, "_production", [config.resolve_production(None, attached=False)]
    )
    row = SimpleNamespace(from_day=DAY, database_mark=mark)
    monkeypatch.setattr(
        charging_switch,
        "_switched_on",
        stand_in(charging_switch._switched_on, lambda *a: row),
    )
    monkeypatch.setattr(charging_switch, "database_mark", lambda db: "here")
    monkeypatch.setattr(charging_switch, "outside_paused", lambda db: False)
    for module in (charging_switch, link):
        monkeypatch.setattr(
            module,
            "reaches_real_people",
            stand_in(module.reaches_real_people, lambda *a: None),
        )
    monkeypatch.setattr(link, "outside_paused", lambda db: False)
    return Database(name)


@pytest.mark.parametrize("road", [*SHUT.values(), RESTORED], ids=[*SHUT, "restored"])
def test_nothing_is_charged(monkeypatch, road) -> None:
    """The charge run, an upgrade, extra use, a moving fee and what may be paid
    ahead all ask one of these."""
    db = _road(monkeypatch, *road)
    assert money.may_charge(db, TENANT, DAY) is False
    assert money.charging_from(db, TENANT) is None


def test_in_the_kits_copy_it_charges(monkeypatch) -> None:
    db = _road(monkeypatch, *OPEN)
    assert money.may_charge(db, TENANT, DAY) is True
    assert money.charging_from(db, TENANT) == DAY
    assert money.stops_shut(db) is False


@pytest.mark.parametrize("road", SHUT.values(), ids=SHUT)
def test_no_press_switches_charging_or_stops_on(monkeypatch, road) -> None:
    db = _road(monkeypatch, *road)
    assert charging_switch.DETAILS_IN_USE.in_use(db, TENANT) is False
    monkeypatch.setattr(charging_switch, "object_session", lambda record: db)
    with pytest.raises(ConflictError, match="can't be switched on"):
        charging_switch.only_one(None, SimpleNamespace(tenant_id=TENANT), None, NOW)
    with pytest.raises(SaidRefusal):
        stop_presses._on(
            SimpleNamespace(db=db, tenant_id=TENANT),
            {"stop_unpaid": "yes", "because": "w"},
        )


def _unpaid(monkeypatch, road) -> tuple[list, SimpleNamespace]:
    db = _road(monkeypatch, *road)
    sent: list = []
    mark = SimpleNamespace(told=False, stops_on=None, seen_at=None, created_at=None)
    monkeypatch.setattr(link, "_mark", stand_in(link._mark, lambda *a: mark))
    monkeypatch.setattr(link, "mark_of", stand_in(link.mark_of, lambda *a: None))
    monkeypatch.setattr(link, "unpriced", stand_in(link.unpriced, lambda *a: False))
    monkeypatch.setattr(link, "_database_now", lambda db: NOW)
    monkeypatch.setattr(link, "_free", stand_in(link._free, lambda *a, **k: NOW))
    monkeypatch.setattr(
        link, "send", stand_in(link.send, lambda *a, **said: sent.append(said))
    )
    link.on_unpaid(
        SimpleNamespace(db=db, tenant_id=TENANT), service_reference="service:1"
    )
    return sent, mark


@pytest.mark.parametrize("road", SHUT.values(), ids=SHUT)
def test_unpaid_stops_nothing_and_keeps_the_mark(monkeypatch, road) -> None:
    sent, mark = _unpaid(monkeypatch, road)
    assert sent == [] and mark.told is False


def test_unpaid_stops_in_the_kits_copy(monkeypatch) -> None:
    sent, mark = _unpaid(monkeypatch, OPEN)
    assert len(sent) == 1 and mark.told is True


@pytest.mark.parametrize(
    ("road", "looked"),
    [*((road, []) for road in SHUT.values()), (OPEN, ["service:1"])],
    ids=[*SHUT, "open"],
)
def test_the_run_warns_and_stops_only_where_open(monkeypatch, road, looked) -> None:
    db = _road(monkeypatch, *road)
    db.scalars = lambda query: SimpleNamespace(all=list)  # type: ignore[attr-defined]
    seen: list = []
    monkeypatch.setattr(
        link, "_waiting", stand_in(link._waiting, lambda *a: {"service:1": "v1"})
    )
    monkeypatch.setattr(
        link, "_resuming", stand_in(link._resuming, lambda *a: (0, None))
    )
    monkeypatch.setattr(
        link,
        "_catch_up_one",
        stand_in(link._catch_up_one, lambda db, t, ref, *a: seen.append(ref)),
    )

    @contextmanager
    def transaction():
        yield db

    link.catch_up(
        SimpleNamespace(transaction=transaction),
        None,
        SimpleNamespace(tenant_id=TENANT, scheduled_for=NOW),
    )
    assert seen == looked


@pytest.mark.parametrize("road", SHUT.values(), ids=SHUT)
def test_nobody_is_warned_of_a_stop(monkeypatch, road) -> None:
    db = _road(monkeypatch, *road)
    monkeypatch.setattr(
        stop_warnings,
        "stops_apply",
        stand_in(stop_warnings.stops_apply, lambda *a: True),
    )
    monkeypatch.setattr(stop_warnings, "running_job", lambda: object())
    monkeypatch.setattr(stop_warnings, "resolve", lambda *a, **k: 3)

    @contextmanager
    def transaction():
        yield db

    done = stop_warnings.warn_prepaid(
        SimpleNamespace(transaction=transaction),
        None,
        SimpleNamespace(tenant_id=TENANT),
    )
    assert done.counters == {"warned": 0, "no_recipient": 0}
    key = f"bounce:{uuid.uuid4()}:1:2027-01-31"
    assert stop_warnings._still_to_stop(db, TENANT, key) == (
        "unpaid services aren't stopped"
    )
    row = SimpleNamespace(bounce_asked_at=None)
    assert stop_warnings.tell_bounced_stop(db, TENANT, None, row, DAY, NOW) is None
    assert row.bounce_asked_at is None


@pytest.mark.parametrize(
    ("road", "asked"),
    [*((road, False) for road in SHUT.values()), (OPEN, True)],
    ids=[*SHUT, "open"],
)
def test_extra_use_and_a_moving_fee_only_where_open(monkeypatch, road, asked) -> None:
    db = _road(monkeypatch, *road)
    payers: list = []
    monkeypatch.setattr(extra_use, "_value", lambda *a: True)
    monkeypatch.setattr(extra_use, "_charge_from", lambda said: DAY)
    monkeypatch.setattr(extra_use, "left_for_good", lambda *a: False)
    monkeypatch.setattr(extra_use, "payer_port", lambda: payers.append(1))
    assert extra_use.can_ask(db, TENANT, uuid.uuid4(), DAY) is False
    assert bool(payers) is asked

    fees: list = []
    charge = SimpleNamespace(
        due_at=NOW,
        price=SimpleNamespace(amount=10, currency=SimpleNamespace(code="NGN")),
    )
    monkeypatch.setattr(moving, "fee_charge", lambda *a: charge)
    monkeypatch.setattr(moving, "company_day", lambda *a: DAY)
    monkeypatch.setattr(moving, "begun_with", lambda *a: None)
    monkeypatch.setattr(moving, "ask_for_charges", lambda *a: fees.append(1))
    monkeypatch.setattr(moving, "still_charging", lambda *a: None)
    row = SimpleNamespace(tenant_id=TENANT, id=uuid.uuid4(), stands=None)
    moving._ask(db, row, actor_ref="job", now=NOW)
    assert bool(fees) is asked


# -- stops made by looking, from the queue, or warned of ----------------------


@pytest.mark.parametrize(
    ("road", "stops"),
    [*((road, False) for road in SHUT.values()), (OPEN, True)],
    ids=[*SHUT, "open"],
)
def test_a_told_mark_stops_only_where_open(monkeypatch, road, stops) -> None:
    db = _road(monkeypatch, *road)
    monkeypatch.setattr(
        service_stops, "link_on", stand_in(service_stops.link_on, lambda *a: True)
    )
    monkeypatch.setattr(
        service_stops,
        "mark_of",
        stand_in(service_stops.mark_of, lambda *a: SimpleNamespace(told=True)),
    )
    assert service_stops.may_stop_service(db, TENANT, "service:1") is stops


@pytest.mark.parametrize(("shut", "sent"), [(True, False), (False, True)])
def test_a_warning_already_queued_goes_only_where_open(monkeypatch, shut, sent) -> None:
    row = SimpleNamespace(tenant_id=TENANT, subscription_id=uuid.uuid4())
    facts = SimpleNamespace(unpaid_version=1, stops_shut=shut)
    source = SimpleNamespace(facts=lambda *a: facts)
    monkeypatch.setattr(ports, "subscriptions", lambda: source)
    monkeypatch.setattr(notices, "link_on", stand_in(notices.link_on, lambda *a: True))
    monkeypatch.setattr(
        notices, "settings_display", lambda *a: SimpleNamespace(timezone=UTC)
    )
    monkeypatch.setattr(
        notices,
        "will_be_stopped",
        stand_in(notices.will_be_stopped, lambda *a: True),
    )
    db = SimpleNamespace(get=lambda *a: row)
    found = notices._still_unpaid(db, TENANT, f"stops_on:{uuid.uuid4()}:2999-01-01")
    assert (found is None) is sent


@pytest.mark.parametrize(
    ("shut", "active", "reaches"),
    [(True, True, False), (False, True, True), (True, False, True)],
    ids=["shut", "open", "paid while shut"],
)
def test_a_queued_charge_stops_only_where_open_and_always_lifts(
    monkeypatch, shut, active, reaches
) -> None:
    facts = SimpleNamespace(stops_shut=shut)
    source = SimpleNamespace(facts=lambda *a: facts)
    monkeypatch.setattr(ports, "subscriptions", lambda: source)
    reached: list = []
    monkeypatch.setattr(events, "_running", stand_in(events._running, lambda *a: []))
    monkeypatch.setattr(
        events,
        "_access",
        stand_in(events._access, lambda *a, **said: reached.append(said["active"])),
    )
    events.prepaid_charge(
        SimpleNamespace(
            tenant_id=TENANT,
            payload={
                "service_reference": str(uuid.uuid4()),
                "signal": "PREPAID_DEPLETED",
                "active": active,
                "source_version": 1,
            },
        ),
        object(),
    )
    assert reached == ([active] if reaches else [])


@pytest.mark.parametrize(
    ("active", "reaches"), [(True, []), (False, [False])], ids=["stop", "lift"]
)
def test_a_queued_charge_with_unknown_facts_only_lifts(
    monkeypatch, active, reaches
) -> None:
    source = SimpleNamespace(facts=lambda *a: None)
    monkeypatch.setattr(ports, "subscriptions", lambda: source)
    reached: list = []
    monkeypatch.setattr(events, "_running", stand_in(events._running, lambda *a: []))
    monkeypatch.setattr(
        events,
        "_access",
        stand_in(events._access, lambda *a, **said: reached.append(said["active"])),
    )
    events.prepaid_charge(
        SimpleNamespace(
            tenant_id=TENANT,
            payload={
                "service_reference": str(uuid.uuid4()),
                "signal": "PREPAID_DEPLETED",
                "active": active,
                "source_version": 1,
            },
        ),
        object(),
    )
    assert reached == reaches


@pytest.mark.parametrize("road", SHUT.values(), ids=SHUT)
def test_paying_lifts_a_stop_while_shut(monkeypatch, road) -> None:
    db = _road(monkeypatch, *road)
    sent: list = []
    monkeypatch.setattr(
        link, "send", stand_in(link.send, lambda *a, **said: sent.append(said))
    )
    monkeypatch.setattr(link, "mark_of", stand_in(link.mark_of, lambda *a: None))
    link.on_paid(
        SimpleNamespace(db=db, tenant_id=TENANT),
        service_reference="service:1",
        active=False,
    )
    assert [said["active"] for said in sent] == [False]


@pytest.mark.parametrize("road", SHUT.values(), ids=SHUT)
def test_staff_are_told_that_nothing_stops(monkeypatch, road) -> None:
    db = _road(monkeypatch, *road)
    said, values = link.standing(db, TENANT)
    assert said.default == charging_switch.STOPS_SHUT and values == {}
    assert "throwaway" not in charging_switch.shut_by_code(db)
    monkeypatch.setattr(
        service_stops, "link_on", stand_in(service_stops.link_on, lambda *a: True)
    )
    monkeypatch.setattr(
        service_stops,
        "untold",
        stand_in(service_stops.untold, lambda *a: (2, DAY)),
    )
    ctx = SimpleNamespace(db=db, tenant_id=TENANT)
    [line] = service_stops._nothing_stops(ctx, service_stops.MINE, bool, None)
    assert line.title.endswith(f"not stopped: {charging_switch.shut_by_code(db)}")


# -- the day `PROVEN` is set --------------------------------------------------


@pytest.mark.parametrize(
    ("mark", "from_day"), [("here", None), ("test:here", None), ("proven:here", DAY)]
)
def test_setting_proven_makes_every_company_press_anew(
    monkeypatch, mark, from_day
) -> None:
    """Whoever sets it keeps this: a switch saved before counts for nothing."""
    db = _road(monkeypatch, "production", "dotmac", mark)
    monkeypatch.setattr(charging_switch, "PROVEN", True)
    assert charging_switch.charging_from(db, TENANT) == from_day


def test_it_is_not_proven() -> None:
    assert charging_switch.PROVEN is False
