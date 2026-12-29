"""The 43 orders of reports (starter-named-cures.md), up to usage's count: one
sign-in connection ("one") counts, "two" says the same server and adds nothing.
The session says 100 and then 300 MB; a new one says 50; what is higher says
450. Each order is told as written and then shuffled, and gives the same
figure."""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

import pytest
from dotmac_network_access import models
from dotmac_network_access.contracts import RecordAccounting
from dotmac_network_access.service import end_by_hand, record_accounting
from dotmac_usage.counting import used_between
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit import test_reports_of_no_session as base

MB, NOON, SERVICES, TENANT = base.MB, base.NOON, base.SERVICES, base.TENANT
_count, _used = base._count, base._used
#: the same database
db = base.db


def say(
    db: Session,
    m: int,
    mb: int,
    *,
    began: int = 60,
    seconds: int | None = None,
    no_duration: bool = False,
    unique: str = "u2",
    kind: str = "interim",
    via: str | None = "one",
    server: str = "192.0.2.1",
    number: str = "0001",
    login: str = "home",
    fingerprint: str | None = None,
) -> None:
    """A report ``m`` minutes before noon of a session begun ``began`` minutes
    before it, told from the sign-in server's row ``unique``."""
    at = NOON - timedelta(minutes=m)
    started = None if no_duration else NOON - timedelta(minutes=began)
    if seconds is None:
        seconds = 0 if no_duration else (began - m) * 60
    record_accounting(
        db,
        tenant_id=TENANT,
        command=RecordAccounting(
            subject_ref=login,
            nas_ref=server,
            session_ref=number,
            event_kind=kind,
            input_octets=mb * MB,
            output_octets=0,
            session_seconds=seconds,
            source_ref=f"row-{via}-{unique}",
            observed_at=at,
            fingerprint=fingerprint or str(uuid4()),
            connection_ref=via,
            unique_ref=unique,
            started_at=started,
        ),
    )


@dataclass(frozen=True)
class Report:
    m: int
    mb: int
    said: dict

    def tell(self, db: Session) -> None:
        say(db, self.m, self.mb, **self.said)


def R(m: int, mb: int, **said: object) -> Report:
    return Report(m, mb, said)


def restart(m: int, via: str = "one") -> Report:
    return R(
        m,
        0,
        kind="accounting-on",
        login="",
        number="0000",
        unique="boot",
        no_duration=True,
        via=via,
    )


STOP = {"kind": "stop"}
TWO = {"via": "two", "unique": "v"}
OVER = R(35, 300, **STOP)  # the session's own stop
ANOTHERS = R(90, 10, via="two", login="other", began=100, unique="w")


@dataclass(frozen=True)
class Order:
    events: tuple[Report, ...]
    #: MB counted for the service after the order.
    counted: int
    #: What the counting connection says afterwards, and what is then counted.
    then: tuple[Report, int] | None = None
    ended_by_hand: bool = False
    others: int = 0
    via: str | None = "one"


ONE_SAYS = (R(10, 450), 450)


def over_two(*events: Report, **more: object) -> Order:
    return Order(events, 300, ONE_SAYS, **more)  # type: ignore[arg-type]


ORDERS: dict[int, Order] = {
    1: Order((R(30, 450), R(45, 200)), 450),
    2: Order((R(30, 450, unique="u3"),), 450),
    3: Order((R(45, 200, unique="u3"),), 300, ONE_SAYS),
    4: Order((R(30, 450, **STOP),), 450),
    5: Order((R(-2880, 300, seconds=1200, **STOP),), 300),
    6: Order((restart(30),), 300),
    7: Order((OVER, R(20, 450)), 450),
    8: Order((OVER, R(20, 50, began=25)), 350),
    9: Order((OVER, R(20, 50, began=25, **STOP)), 350),
    10: Order((R(20, 50, began=25),), 350),
    11: Order(
        (R(30, 450, **TWO), R(30, 450), R(20, 450, **STOP), R(20, 450, **TWO, **STOP)),
        450,
    ),
    12: over_two(R(30, 400, **TWO)),
    13: over_two(R(30, 200, **TWO, **STOP)),
    14: over_two(R(45, 300, **TWO, **STOP)),
    15: over_two(R(39, 300, **TWO, **STOP)),
    16: over_two(OVER, R(30, 450, **TWO)),
    17: over_two(restart(35), R(30, 450, **TWO)),
    18: over_two(R(36, 450, **TWO), OVER),
    19: over_two(OVER, R(30, 300, **TWO)),
    20: over_two(ANOTHERS, R(30, 450, **TWO)),
    21: over_two(R(90, 10, via="two", began=100, unique="w"), R(30, 450, **TWO)),
    22: over_two(R(41, 450, **TWO)),
    23: over_two(R(41, 450, **TWO, **STOP)),
    24: Order((R(20, 450),), 450, ended_by_hand=True),
    25: Order((R(20, 450, unique="u3"),), 450, ended_by_hand=True),
    26: Order((R(20, 50, began=25, unique="u3"),), 350, ended_by_hand=True),
    27: over_two(R(30, 450, **TWO), ended_by_hand=True),
    28: Order((R(70, 4000, began=120, unique="u1", **STOP),), 300),
    29: over_two(R(70, 4000, began=120, via="two", unique="u1", **STOP)),
    30: Order((R(30, 450, fingerprint="same"), R(30, 450, fingerprint="same")), 450),
    31: Order((R(20, 450),), 450),
    32: over_two(R(30, 300), R(25, 300, **TWO), via=None),
    33: Order(
        (
            # heard before the session: its first counter is then counted
            R(59, 0, login="other", server="192.0.2.2", via="two", unique="w"),
            R(30, 50, login="other", server="192.0.2.2", via="two", unique="w"),
        ),
        300,
        others=50,
    ),
    34: Order((R(30, 350, began=59, **TWO),), 300, (R(20, 350, began=59), 350)),
    35: Order((R(31, 300, **STOP), R(20, 50, began=29)), 350),
    36: Order((OVER, R(20, 300, no_duration=True)), 300),
    37: Order((restart(30, via="two"),), 300),
    38: Order((restart(90),), 300),
    39: over_two(R(30, 450, **TWO, **STOP)),
    40: over_two(R(45, 200, **TWO, **STOP)),
    41: Order((), 300),
    42: Order(
        (
            R(59, 0, login="other", server="192.0.2.2", unique="w"),
            R(30, 50, login="other", server="192.0.2.2", unique="w"),
            R(30, 900, server="unknown", number="0002", unique="x"),
        ),
        300,
        others=50,
    ),
    43: over_two(ANOTHERS, R(45, 200, **TWO)),
}


def _running(db: Session, via: str | None) -> None:
    say(db, 120, 0, began=180, login="other", number="0009", unique="o", via=via)
    say(db, 50, 100, via=via)
    say(db, 40, 300, via=via)


def _told(db: Session, order: Order, events: tuple[Report, ...]) -> None:
    _running(db, order.via)
    if order.ended_by_hand:
        (held,) = db.scalars(
            select(models.AccessSession).where(
                models.AccessSession.subject_ref == "home"
            )
        )
        end_by_hand(
            db, tenant_id=TENANT, session_id=held.id, reason="silent", actor_ref="t"
        )
    for event in events:
        event.tell(db)
    _count(db)


def _others(db: Session) -> int:
    return used_between(db, TENANT, SERVICES["other"], NOON.date(), NOON.date())


def test_every_order_of_the_table_is_here() -> None:
    assert sorted(ORDERS) == list(range(1, 44))


@pytest.mark.parametrize("number", sorted(ORDERS))
def test_an_order_as_written(number: int, db: Session) -> None:
    order = ORDERS[number]
    _told(db, order, order.events)
    later = NOON + timedelta(days=3)
    assert (_used(db, later), _others(db)) == (order.counted * MB, order.others * MB)
    if order.then is not None:
        said, counted = order.then
        said.tell(db)
        _count(db)
        assert _used(db, later) == counted * MB


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize(
    "number", sorted(n for n, o in ORDERS.items() if len(o.events) > 1)
)
def test_an_order_shuffled(number: int, seed: int, db: Session) -> None:
    order = ORDERS[number]
    events = list(order.events)
    random.Random(seed).shuffle(events)  # noqa: S311  (the same order each run)
    _told(db, order, tuple(events))
    assert _used(db, NOON + timedelta(days=3)) == order.counted * MB


def test_a_clock_three_minutes_fast(db: Session) -> None:
    # Codex's example: 110 used, the second session running
    say(db, 60, 0, unique="a", kind="start")
    say(db, 59, 100, unique="a", **STOP)
    say(db, 57, 0, began=57, unique="b", kind="start")
    say(db, 56, 100, began=57, via="two", unique="a2", **STOP)
    say(db, 52, 10, began=57, unique="b")
    _count(db)
    assert _used(db) == 110 * MB
    states = sorted(
        row.state
        for row in db.scalars(
            select(models.AccessSession).where(
                models.AccessSession.connection_ref == "one"
            )
        )
    )
    assert states == ["active", "closed"]


def test_a_day_old_session_on_the_other_server_is_not_counted_again(
    db: Session,
) -> None:
    # Fable's: never 203 of 103 used; the rest when "one" says it again
    say(db, 1500, 0, began=1500, unique="a", kind="start")
    say(db, 100, 100, began=1500, unique="a")
    say(db, 30, 103, via="two", unique="b", no_duration=True)
    _count(db)
    since = NOON.date() - timedelta(days=3)
    counted = lambda: used_between(  # noqa: E731
        db, TENANT, SERVICES["home"], since, NOON.date()
    )
    assert counted() == 100 * MB
    say(db, 10, 103, began=1500, unique="a")
    _count(db)
    assert counted() == 103 * MB
