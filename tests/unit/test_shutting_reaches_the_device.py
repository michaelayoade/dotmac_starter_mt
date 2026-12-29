"""Shutting passes the integrator's real gate with equipment control off, and
nothing else does; and it waits for no other change."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from dotmac_integration import equipment
from dotmac_integration.manifest import module as integration
from dotmac_kernel import module_choice
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_network_control import desired
from dotmac_network_control.manifest import module as network_control
from dotmac_network_control.models import ChangeStatus, DeviceChange, DeviceSection
from dotmac_network_control.sending_link import OFF
from dotmac_network_control.sending_link import module as link
from sqlalchemy import select

from tests.unit.test_device_changes import (
    ACS_ANSWER,
    NOW,
    Carrier,
    _outside,
    _paths,
    db,
    held,
    opener,
    planned,
)

__all__ = ["db", "held"]
_OFF = {"network_control", "network_control_sending"}
_OPENED = dict(
    ACS_ANSWER, values={"Example.SSID": {"value": "new-name", "type": "xsd:string"}}
)


class Gated(Carrier):
    """The stand-in for the device only: what is sent asks the integrator's own
    gate, as its submit does."""

    def send(self, db, tenant_id, connection, capability_id, operation, body, key, *a):
        if why := equipment.why_not(db, tenant_id, connection, capability_id, key):
            raise ValueError(why)
        return super().send(
            db, tenant_id, connection, capability_id, operation, body, key
        )


@pytest.fixture
def off(monkeypatch):
    registry = ContributionRegistry([integration, network_control, link])
    install_contributions(registry, disabled=_OFF)
    monkeypatch.setattr(module_choice, "_applied", set(_OFF))


def test_with_control_off_shutting_is_sent_and_nothing_else(db, held, off):
    tenant, ask = _outside(db, held)
    carrier = Gated(ACS_ANSWER)
    held["remote_access_parameters"] = _paths("Example.SSID")
    desired.carry_remote_access(db, opened=True, **ask)
    part = db.scalar(select(DeviceSection).where(DeviceSection.tenant_id == tenant))
    # an opening queued before is refused by the gate
    change = planned(db, tenant, part.id, carrier)
    assert (
        equipment.why_not(
            db, tenant, "acs", "acs.device.change.v1", f"device-change:{change}"
        )
        == OFF
    )
    desired.move_change(db.get(DeviceChange, change), ChangeStatus.CANCELLED)
    carrier.answer = _OPENED
    desired.carry_remote_access(db, opened=False, **ask)
    desired.run_devices(opener(db), carrier, tenant, NOW, closing_only=True)
    assert [sent[1] for sent in carrier.sent] == ["parameters.set"]


def test_shutting_goes_past_a_waiting_change_and_leaves_it(db, held, off):
    tenant, ask = _outside(db, held)
    carrier = Gated(_OPENED)
    held["remote_access_parameters"] = _paths("Example.SSID")
    desired.carry_remote_access(db, opened=True, **ask)
    part = db.scalar(select(DeviceSection).where(DeviceSection.tenant_id == tenant))
    waiting = DeviceChange
    other = desired.set_wanted(
        db,
        tenant_id=tenant,
        access_id=part.access_id,
        section="configuration",
        wanted={"parameters": {"Example.Wifi": {"value": "a", "type": "xsd:string"}}},
        writer="pon_access",
        actor_ref="p",
        now=NOW,
    )
    carrier.answer = dict(
        _OPENED,
        values={"Example.Wifi": {"value": "b", "type": "xsd:string"}},
    )
    change = planned(db, tenant, other, carrier)
    carrier.answer = _OPENED
    desired.carry_remote_access(db, opened=False, **ask)
    desired.run_devices(opener(db), carrier, tenant, NOW, closing_only=True)
    assert db.get(waiting, change).state is ChangeStatus.APPROVAL
    assert len(carrier.sent) == 1
    assert desired.open_change(db, tenant, part.access_id, True) is not None


def test_an_opening_left_unsent_is_never_sent_after_the_access_ended(db, held, off):
    tenant, ask = _outside(db, held)
    carrier = Gated(ACS_ANSWER)
    held["remote_access_parameters"] = _paths("Example.SSID")
    desired.carry_remote_access(db, opened=True, **ask)
    part = db.scalar(select(DeviceSection).where(DeviceSection.tenant_id == tenant))
    opening = planned(db, tenant, part.id, carrier)
    carrier.answer = _OPENED
    desired.carry_remote_access(db, opened=False, **ask)
    assert not desired.send(db, carrier, tenant_id=tenant, change_id=opening)
    assert db.get(DeviceChange, opening).state is ChangeStatus.CANCELLED
    assert carrier.sent == []


def test_with_control_off_a_shortened_end_passes_the_real_gate(db, held, off):
    tenant, ask = _outside(db, held)
    held["remote_access_parameters"] = json.dumps(
        {
            "Example.SSID": {
                "open": "new-name",
                "closed": "old-name",
                "type": "xsd:string",
            },
            "Example.Until": {"until": True, "type": "xsd:dateTime"},
        }
    )
    values = {
        "Example.SSID": {"value": "new-name", "type": "xsd:string"},
        "Example.Until": {"value": "2030-01-02T14:00:00", "type": "xsd:dateTime"},
    }
    carrier = Gated(dict(ACS_ANSWER, values=values))
    until = datetime(2030, 1, 2, 12, tzinfo=UTC)
    desired.carry_remote_access(db, opened=True, until=until, **ask)
    desired.run_devices(opener(db), carrier, tenant, NOW, closing_only=True)
    assert [sent[1] for sent in carrier.sent] == ["parameters.set"]


def test_an_opening_that_still_fits_is_sent_by_the_run(db, held):
    tenant, ask = _outside(db, held)
    carrier = Carrier(ACS_ANSWER)
    held["remote_access_parameters"] = _paths("Example.SSID")
    desired.carry_remote_access(db, opened=True, **ask)
    desired.run_devices(opener(db), carrier, tenant, NOW)
    assert [sent[1] for sent in carrier.sent] == ["parameters.set"]
    assert carrier.sent[0][2]["set"] == {
        "Example.SSID": {"value": "new-name", "type": "xsd:string"}
    }
