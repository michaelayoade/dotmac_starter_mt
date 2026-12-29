"""Outside production nothing is charged, told or stopped while a connection
reaches real people; in production the same connections hinder nothing.

Not run: testing is off."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from dotmac_integration import outward
from dotmac_integration.spi import ConnectorMode
from dotmac_kernel import channels
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging_switch, jobs, service_stops_link

TENANT = uuid.uuid4()


def _installation(name: str, key: str, environment: str = "production"):
    return SimpleNamespace(name=name, connector_key=key, environment=environment)


@pytest.mark.parametrize(
    ("capability", "environment", "mode", "counts"),
    [
        ("payments.intent.v1", "production", True, True),
        ("payments.intent.v1", "sandbox", True, True),
        # a payment connection that doesn't say is taken as live
        ("payments.intent.v1", "production", None, True),
        ("payments.intent.v1", "production", False, False),
        ("email.send.v1", "production", None, True),
        ("email.send.v1", "test", None, False),
        ("email.send.v1", "sandbox", None, False),
        ("list.read.v1", "production", None, False),
        # a stop on a test copy must not cut a real customer's line
        ("router.row.change.v1", "production", None, True),
        ("radius.projection.v1", "production", None, True),
        ("router.row.change.v1", "test", None, False),
        ("not.declared.v1", "production", None, True),
    ],
)
def test_what_counts_as_reaching_people(
    monkeypatch, capability: str, environment: str, mode, counts: bool
) -> None:
    rows = [(_installation("One", "some", environment), capability)]
    db = SimpleNamespace(
        connection=lambda: None,
        execute=lambda query: SimpleNamespace(all=lambda: rows),
    )
    monkeypatch.setattr(
        outward.sa, "inspect", lambda c: SimpleNamespace(has_table=lambda *a, **k: True)
    )
    monkeypatch.setattr(outward, "_mode", stand_in(outward._mode, lambda *a: mode))
    modes = {
        "email.send.v1": ConnectorMode.DELIVERY,
        "router.row.change.v1": ConnectorMode.DELIVERY,
        "radius.projection.v1": ConnectorMode.PROVISION,
        "list.read.v1": ConnectorMode.POLL,
    }
    plugin = SimpleNamespace(
        message_channels={"email": "email.send.v1"},
        modes=frozenset(),
        manifest=SimpleNamespace(
            require_declares=lambda cap: SimpleNamespace(modes=frozenset({modes[cap]}))
        ),
    )
    monkeypatch.setattr(
        outward,
        "connector_registry",
        lambda: SimpleNamespace(plugin=lambda key: plugin),
    )
    monkeypatch.setattr(outward.sa, "select", lambda *a: _Query())
    real, said_test = outward.live_outward(db, TENANT)
    assert real == (("One",) if counts else ())
    marked = environment != "production" and not capability.startswith("payments.")
    assert said_test == (("One",) if marked and capability != "list.read.v1" else ())


class _Query:
    def join(self, *a):
        return self

    def where(self, *a):
        return self


def test_production_is_not_asked_at_all(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(charging_switch, "in_production", lambda: True)
    monkeypatch.setattr(
        charging_switch,
        "live_outward",
        stand_in(
            charging_switch.live_outward, lambda *a: pytest.fail("asked in production")
        ),
    )
    assert charging_switch.reaches_real_people(None, TENANT) is None


@pytest.mark.parametrize(("names", "shut"), [((), False), (("Paystack",), True)])
def test_elsewhere_a_live_connection_is_named(monkeypatch, names, shut) -> None:
    monkeypatch.setattr(charging_switch, "in_production", lambda: False)
    monkeypatch.setattr(
        charging_switch,
        "live_outward",
        stand_in(charging_switch.live_outward, lambda *a: names),
    )
    said = charging_switch.reaches_real_people(None, TENANT)
    assert ("Paystack" in said) if shut else said is None


def test_the_waiting_charges_run_does_nothing_then(monkeypatch) -> None:
    monkeypatch.setattr(jobs, "running_job", lambda: "job")
    monkeypatch.setattr(jobs, "job_time", lambda c: None)
    monkeypatch.setattr(
        jobs,
        "reaches_real_people",
        stand_in(jobs.reaches_real_people, lambda *a: "a live connection"),
    )
    monkeypatch.setattr(
        jobs,
        "drop_settled",
        stand_in(jobs.drop_settled, lambda *a: pytest.fail("went on")),
    )
    sessions = SimpleNamespace(transaction=lambda: nullcontext(None))
    outcome = jobs.waiting_charges(sessions, None, SimpleNamespace(tenant_id=TENANT))
    assert outcome.detail == "live_connection"


def test_no_stop_is_sent_and_paying_still_switches_on(monkeypatch) -> None:
    monkeypatch.setattr(charging_switch, "PROVEN", True)  # the lock: its own cases
    sent: list[bool] = []
    monkeypatch.setattr(
        service_stops_link,
        "reaches_real_people",
        stand_in(service_stops_link.reaches_real_people, lambda *a: "live"),
    )
    monkeypatch.setattr(
        service_stops_link,
        "send",
        stand_in(
            service_stops_link.send, lambda *a, **said: sent.append(said["active"])
        ),
    )
    mark = SimpleNamespace(told=False, stops_on=None)
    monkeypatch.setattr(
        service_stops_link, "_mark", stand_in(service_stops_link._mark, lambda *a: mark)
    )
    monkeypatch.setattr(
        service_stops_link,
        "mark_of",
        stand_in(service_stops_link.mark_of, lambda *a: None),
    )
    ctx = SimpleNamespace(db=SimpleNamespace(flush=lambda: None), tenant_id=TENANT)
    service_stops_link.on_unpaid(ctx, service_reference="s", active=True)
    assert sent == [] and mark.told is False
    service_stops_link.on_paid(ctx, service_reference="s", active=False)
    assert sent == [False]


@pytest.mark.parametrize("production", [False, True])
def test_with_nobody_to_say_it_counts_as_reaching(monkeypatch, production) -> None:
    monkeypatch.setattr(charging_switch, "in_production", lambda: production)
    monkeypatch.setattr(channels, "outward_reader", lambda: None)
    said = charging_switch.reaches_real_people(None, TENANT)
    assert (said is None) is production
