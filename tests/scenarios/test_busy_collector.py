"""Network control case (finding N4): a router that is not read because the
collector is busy is not recorded as unreachable.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_assurance.models import Incident
from dotmac_network_control import desired, tasks
from dotmac_network_control.readings import Readings
from dotmac_network_observability import collector
from dotmac_network_observability.models import WatchedDevice
from sqlalchemy import select

from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import NETWORK


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J29")
def test_missing_evidence_is_not_an_outage(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    device = f"r-{held.run[:8]}"
    with cast.staff("network", NETWORK) as ctx:
        desired.attach(
            ctx.db,
            tenant_id=ctx.tenant_id,
            device_ref=device,
            device_type="routeros",
            connection="router-1",
            remote_ref=f"made-up-{held.run[:8]}",
        )

    class Carrier:
        def __init__(self, says: str) -> None:
            self.says = says

        def read(self, *args: object, **kwargs: object) -> dict[str, object]:
            raise LookupError(self.says)

    def seen(says: str) -> object:
        return Readings(lambda: Carrier(says)).read(
            lambda: tenant_session(cast.engine, cast.organisation),
            cast.organisation,
            device,
            (),
        )

    # the words the integrator's carrier really raises
    assert seen("timeout") == {"reachable": (0, "yes_no")}, "silence is measured"
    for says in ("device_busy", "unauthorized_provider_session"):
        assert seen(says) is None, f"{says} is kept as a reading"
    _proposes_from_silence_only(cast, held, device, seen)
    _collect_job(cast, held, monkeypatch, Carrier)


def _collect_job(
    cast: Cast,
    held: Held,
    monkeypatch: pytest.MonkeyPatch,
    silent: Callable[[str], object],
) -> None:
    """The job itself, against a made-up way to the devices."""

    class Answering:
        def read(self, *args: object) -> dict[str, object]:
            return {"resource": {"cpu-load": "3"}}

    for carrier, kept in ((silent("device_busy"), False), (Answering(), True)):
        monkeypatch.setattr(tasks, "_CARRIER", [carrier])
        with cast.staff("noc", NETWORK) as ctx:
            row = ctx.db.get(WatchedDevice, UUID(held.ids["watched"]))
            row.read_at = None
        outcome = cast.run_job("network_observability", "collect_readings")
        read = outcome.counters["read"]  # type: ignore[attr-defined]
        assert (read > 0) is kept, f"the job read {read}"


def _proposes_from_silence_only(
    cast: Cast, held: Held, device: str, seen: Callable[[str], object]
) -> None:
    """Gap 113. Code: network_control/readings.py (busy answers None),
    network_observability/collector.py (collect keeps only an answer; keep and
    judge raise the alarm) and network_assurance/outages.py propose, run by the
    job name_who_is_hit."""
    rights = frozenset(
        {
            "network_observability.watched_device.read",
            "network_observability.watched_device.change",
            "network_observability.alarm_rule.read",
            "network_observability.alarm_rule.change",
        }
    )
    with cast.staff("noc", rights) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:watched",
            "watched",
            "watched_device",
            given={"device_ref": device, "interfaces": ""},
        )
        make(
            ctx,
            held,
            f"walk:{held.run}:rule",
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

    def collected(readings: object) -> list[Incident]:
        """What the collect job does with one reading, then the proposals."""
        if readings is not None:
            with cast.staff("noc", rights) as ctx:
                row = ctx.db.get(WatchedDevice, UUID(held.ids["watched"]))
                collector.keep(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    device=row,
                    readings=readings,
                    now=datetime.now(UTC),
                )
        cast.run_job("network_assurance", "name_who_is_hit")
        with cast.staff("noc", rights) as ctx:
            return list(ctx.db.scalars(select(Incident)).all())

    assert not collected({"reachable": (1, "yes_no")})
    assert not collected(seen("device_busy")), "a busy collector proposed an outage"
    proposed = collected(seen("timeout"))
    assert [row.state for row in proposed] == ["proposed"], "silence proposes one"
