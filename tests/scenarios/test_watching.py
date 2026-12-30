"""The network manager says when somebody is to be alarmed; the network
operator watches a router, sees it stop answering, takes the alarm, and sees it
close when the router answers again. When the router and the OLT behind it are
both silent, the lower alarm hangs under the upper one and one outage is
declared. The readings are later shown hour by hour.

The way to the devices is stood in: nothing is contacted. Between readings a
device's turn is brought forward, as time passing would, and the hourly job is
told it is later. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_assurance.models import Incident
from dotmac_network_control import desired, tasks
from dotmac_network_observability import collector
from dotmac_network_observability.models import Alert, MeasurementHour, WatchedDevice
from sqlalchemy import select

from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast, pressable, seen
from tests.scenarios.roles import SETUP
from tests.scenarios.test_ip_addresses import OPERATOR

MANAGER = ("network manager", "network_manager")


class _Router:
    """What the integrator's carrier answers for this router."""

    def __init__(self) -> None:
        self.silent = False

    def read(self, *args: object, **kwargs: object) -> dict[str, Any]:
        if self.silent:
            raise LookupError("timeout")
        return {"resource": {"cpu-load": "3"}}


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J29")
def test_a_router_stops_answering_and_comes_back(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    device = f"r-{held.run[:8]}"
    router = _Router()
    monkeypatch.setattr(tasks, "_CARRIER", [router])
    with cast.staff("setup", SETUP) as ctx:
        desired.attach(
            ctx.db,
            tenant_id=ctx.tenant_id,
            device_ref=device,
            device_type="routeros",
            connection="router-1",
        )
    with cast.acting(*MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:rule",
            "rule",
            "alarm_rule",
            given={
                "name": "Not answering",
                "metric_code": "reachable",
                "compare": "below",
                "threshold": "1",
                "for_readings": "1",
                "severity": "critical",
            },
        )
    with cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:watched",
            "watched",
            "watched_device",
            given={"device_ref": device, "interfaces": ""},
        )
    watched = UUID(held.ids["watched"])
    with cast.acting(*OPERATOR) as ctx:
        act(ctx, held, f"{key}:start", "watched", "watched_device", "start")

    def collect() -> None:
        with cast.acting(*OPERATOR) as ctx:
            ctx.db.get(WatchedDevice, watched).read_at = None
        cast.run_job("network_observability", "collect_readings")

    def answers() -> str:
        with cast.acting(*OPERATOR) as ctx:
            row = seen(ctx, "watched_device", watched)
            assert row is not None, "the operator does not see the router"
            return str(row["reachable"])

    def alerts(ctx: Any) -> list[Alert]:
        return list(
            ctx.db.scalars(
                select(Alert).where(
                    Alert.tenant_id == ctx.tenant_id, Alert.subject_ref == device
                )
            )
        )

    collect()
    assert answers() == "up"
    router.silent = True
    collect()
    assert answers() == "down"
    with cast.acting(*OPERATOR) as ctx:
        (alert,) = alerts(ctx)
        assert alert.state == "open", alert.state
        number = alert.id
        assert "take" in pressable(ctx, "alert", number)
        carry_out(ctx, Alert, "take", number, key=f"{key}:take")
    with cast.acting(*OPERATOR) as ctx:
        row = ctx.db.get(Alert, number, populate_existing=True)
        assert row.taken_at is not None, "nobody has it"
        assert "take" not in pressable(ctx, "alert", number), "taken twice"

    router.silent = False
    collect()
    assert answers() == "up"
    with cast.acting(*OPERATOR) as ctx:
        (alert,) = alerts(ctx)
        assert alert.state != "open", "the alarm stands although the router answers"


class _FifteenDaysOn(datetime):
    """The clock of the hourly job, past the days single readings are kept."""

    @classmethod
    def now(cls, tz: Any = None) -> datetime:
        return datetime.now(tz or UTC) + timedelta(days=15)


@pytest.mark.journey("J29")
def test_one_outage_for_a_router_and_the_olt_behind_it(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    upper, lower = f"r-{held.run[:8]}", f"o-{held.run[:8]}"
    devices = _Router()
    monkeypatch.setattr(tasks, "_CARRIER", [devices])
    with cast.staff("setup", SETUP) as ctx:
        for name in (upper, lower):
            desired.attach(
                ctx.db,
                tenant_id=ctx.tenant_id,
                device_ref=name,
                device_type="routeros",
                connection="router-1",
            )
    with cast.acting(*MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:rule",
            "rule",
            "alarm_rule",
            given={
                "name": "Not answering",
                "metric_code": "reachable",
                "compare": "below",
                "threshold": "1",
                "for_readings": "1",
                "severity": "critical",
            },
        )
    # the operator writes down that the OLT is fed by the router, and watches both
    with cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:link",
            "link",
            "network_link",
            given={
                "left_ref": upper,
                "right_ref": lower,
                "kind": "physical",
                "direction": "directed",
            },
        )
    for name, device in (("upper", upper), ("lower", lower)):
        with cast.acting(*OPERATOR) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "watched_device",
                given={"device_ref": device, "interfaces": ""},
            )
        with cast.acting(*OPERATOR) as ctx:
            act(ctx, held, f"{key}:{name}:start", name, "watched_device", "start")

    def collect() -> None:
        with cast.acting(*OPERATOR) as ctx:
            for name in ("upper", "lower"):
                ctx.db.get(WatchedDevice, UUID(held.ids[name])).read_at = None
        cast.run_job("network_observability", "collect_readings")

    def alarm(ctx: Any, device: str) -> Alert:
        return ctx.db.scalars(
            select(Alert).where(
                Alert.tenant_id == ctx.tenant_id, Alert.subject_ref == device
            )
        ).one()

    collect()
    devices.silent = True
    collect()
    with cast.acting(*OPERATOR) as ctx:
        above, below = alarm(ctx, upper), alarm(ctx, lower)
        assert below.under_id == above.id, "the lower alarm does not hang"
        assert above.under_id is None, "the upper alarm hangs"
        above_id, below_id = above.id, below.id
    with (
        pytest.raises(ActionRefused, match=r"refused\.hangs"),
        cast.acting(*OPERATOR) as ctx,
    ):
        carry_out(
            ctx,
            Alert,
            "declare_outage",
            below_id,
            key=f"{key}:below",
            values={"what": "No service in the area"},
        )
    with cast.acting(*OPERATOR) as ctx:
        carry_out(
            ctx,
            Alert,
            "declare_outage",
            above_id,
            key=f"{key}:above",
            values={"what": "No service in the area"},
        )
    with cast.acting(*OPERATOR) as ctx:
        (outage,) = ctx.db.scalars(
            select(Incident).where(Incident.tenant_id == ctx.tenant_id)
        ).all()
        shown = seen(ctx, "incident", outage.id)
        assert shown is not None, "the operator does not see the outage"
        assert shown["summary"] == "No service in the area", shown

    # past the days single readings are kept, they are one line an hour
    devices.silent = False
    collect()
    with planted(collector, "datetime", _FifteenDaysOn):
        cast.run_job("network_observability", "roll_up_readings")
    with cast.acting(*OPERATOR) as ctx:
        lines = ctx.db.scalars(
            select(MeasurementHour.id).where(
                MeasurementHour.tenant_id == ctx.tenant_id,
                MeasurementHour.subject_ref == upper,
                MeasurementHour.metric_code == "reachable",
            )
        ).all()
        assert lines, "no hourly line was made"
        rows = [seen(ctx, "measurement_hour", line) for line in lines]
        assert None not in rows, "the operator does not see an hourly line"
        assert min(row["lowest"] for row in rows) == 0, rows
        assert max(row["highest"] for row in rows) == 1, rows
