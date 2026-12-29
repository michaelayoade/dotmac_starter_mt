"""A customer's first device is given to their service (D-1436).

Written from the rules: one device a service, nothing to an ended one.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import action_preview
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.lists import ActionRefused, Worked
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_pon_access import definitions, service
from dotmac_pon_access.manifest import module

NOW = datetime(2030, 1, 1, tzinfo=UTC)


class Ended:
    def ended(self, db, tenant_id, refs):
        return set(refs)


@pytest.fixture(autouse=True)
def composed():
    install_contributions(ContributionRegistry([module]))


class Device:
    state = "admitted"


class Held:
    """A session that answers the one question asked before assigning."""

    def __init__(self, found):
        self.found = found

    def scalar(self, query):
        return self.found


@pytest.fixture
def device(monkeypatch):
    monkeypatch.setattr(service, "_held", lambda db, tenant, ont: Device())


def give(db):
    return service.give_to_service(
        db, tenant_id=uuid4(), ont_id=uuid4(), service_ref=str(uuid4()), now=NOW
    )


def test_a_service_with_a_device_is_given_no_second_one(device):
    with pytest.raises(service.HasADevice):
        give(Held(uuid4()))


def test_nothing_is_given_to_an_ended_service(device, monkeypatch):
    monkeypatch.setattr(service, "_has_ended", lambda db, tenant, ref: True)
    with pytest.raises(service.ServiceEnded):
        give(Held(None))


def test_the_giving_is_announced_among_the_modules_events():
    assert isinstance(module, ModuleManifest)
    assert service.GIVEN_EVENT in module.outbox_event_types


def test_a_visit_of_another_service_is_refused(monkeypatch):
    monkeypatch.setattr(definitions, "record_title", lambda *a: "x")
    monkeypatch.setattr(definitions, "visit_service", lambda *a: "another")
    monkeypatch.setattr(definitions, "_service_facts", lambda *a: None)
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    with pytest.raises(ActionRefused):
        definitions._chosen(ctx, {"service": str(uuid4()), "visit": str(uuid4())})


def test_giving_tells_of_it_and_does_nothing_else(device, monkeypatch):
    """What reaches equipment is what an assignment and its one message do."""
    told = []
    monkeypatch.setattr(service, "_has_ended", lambda *a: False)
    monkeypatch.setattr(
        service,
        "assign_ont",
        lambda db, **kwargs: SimpleNamespace(id=uuid4(), serial_number="SERIAL0001"),
    )
    monkeypatch.setattr(
        service,
        "enqueue_event",
        stand_in(
            service.enqueue_event,
            lambda db, **kwargs: told.append(kwargs["event_type"]),
        ),
    )
    give(Held(None))
    assert told == [service.GIVEN_EVENT]


def test_the_form_names_both_records_in_full() -> None:
    """A box whose record is named short is never drawn (D-1462)."""
    give = definitions._HAND_OUT_ACTIONS[0]
    assert {field.name: field.record for field in give.ask} == {
        "service": "services.service",
        "visit": "work_orders.visit",
    }


@pytest.mark.parametrize("reads", [True, False])
def test_giving_is_offered_only_to_who_reads_services(monkeypatch, reads):
    monkeypatch.setattr(definitions, "_services_kept", lambda ctx: True)
    ctx = SimpleNamespace(can=lambda right: reads)
    assert definitions._may_give(ctx) is reads


def test_giving_is_confirmed_by_what_was_shown(monkeypatch):
    """The page shows whose service it is, then presses with that seal (D-1475)."""
    given: list[object] = []
    monkeypatch.setattr(definitions, "_chosen", lambda *a: ("service", None, None))
    monkeypatch.setattr(service, "give_to_service", lambda *a, **k: given.append(k))
    monkeypatch.setattr(
        action_preview, "work_out", lambda ctx, works_out, one, values: works_out()
    )
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), actor_id="me", now=NOW)
    ont = uuid4()

    def press(seal, customer):
        works = lambda: Worked(("Customer",), ((customer,),))  # noqa: E731
        with (
            action_preview.asking(seal),
            action_preview.calculated(ctx, "give", str(ont), {}, works),
        ):
            definitions._give(ctx, ont, {})

    with pytest.raises(action_preview.PreviewAsked) as shown:
        press("", "One")
    seal = shown.value.preview.seal
    with pytest.raises(action_preview.PreviewAsked) as again:
        press(seal, "Another")
    assert again.value.differs and not given
    press(seal, "One")
    assert len(given) == 1
