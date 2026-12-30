"""Nothing is sent to equipment unless a gate says it may."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_integration import equipment
from dotmac_integration.spi import ConnectorMode


def _gates(monkeypatch, *gates):
    monkeypatch.setattr(equipment, "active_contributions", lambda point: gates)


def _ask(capability="made.up.change.v1"):
    return equipment.why_not(None, uuid4(), "made up", capability, "c1")


def _declared(name, *required):
    contract = SimpleNamespace(
        command_schema={"required": list(required)},
        owner=SimpleNamespace(module="made"),
    )
    return SimpleNamespace(declared_ids=frozenset({name}), get=lambda _: contract)


def test_a_capability_no_gate_answers_for_is_refused(monkeypatch):
    _gates(monkeypatch)
    assert _ask() == equipment.NO_GATE


def test_the_gate_decides_and_no_answer_is_refused(monkeypatch):
    said = ["", "not sent: off"]
    gate = equipment.SendGate("made", ("made.up.change.v1",), lambda *a: said.pop(0))
    _gates(monkeypatch, gate)
    assert _ask() == ""
    assert _ask() == "not sent: off"
    assert _ask() == equipment.FAILED


def test_an_application_with_a_send_no_gate_covers_does_not_load(monkeypatch):
    monkeypatch.setattr(
        equipment,
        "capability_registry",
        lambda: _declared("other.change.v1"),
    )
    capability = SimpleNamespace(
        capability_id="other.change.v1", modes=frozenset({ConnectorMode.PROVISION})
    )
    plugin = SimpleNamespace(manifest=SimpleNamespace(capabilities=(capability,)))
    with pytest.raises(equipment.UngatedSend):
        equipment.require_gated((), SimpleNamespace(plugins=(plugin,)))


@pytest.mark.parametrize("required", [("operation",), ()])
def test_a_change_carried_out_by_request_does_not_load(monkeypatch, required):
    monkeypatch.setattr(
        equipment,
        "capability_registry",
        lambda: _declared("request.change.v1", *required),
    )
    gate = equipment.SendGate("made", ("request.change.v1",), lambda *a: "")
    capability = SimpleNamespace(
        capability_id="request.change.v1", modes=frozenset({ConnectorMode.REQUEST})
    )
    plugin = SimpleNamespace(manifest=SimpleNamespace(capabilities=(capability,)))
    with pytest.raises(equipment.UngatedSend):
        equipment.require_gated((gate,), SimpleNamespace(plugins=(plugin,)))


def test_equipment_said_neither_to_change_nor_to_read_does_not_load(monkeypatch):
    names = frozenset({"made.change.v1", "made.forgotten.v1"})
    contract = SimpleNamespace(command_schema={}, owner=SimpleNamespace(module="made"))
    monkeypatch.setattr(
        equipment,
        "capability_registry",
        lambda: SimpleNamespace(declared_ids=names, get=lambda _: contract),
    )
    gate = equipment.SendGate("made", ("made.change.v1",), lambda *a: "")
    plugin = SimpleNamespace(
        manifest=SimpleNamespace(
            capabilities=(
                SimpleNamespace(
                    capability_id="made.forgotten.v1",
                    modes=frozenset({ConnectorMode.REQUEST}),
                ),
            )
        )
    )
    with pytest.raises(equipment.UngatedSend, match="made.forgotten.v1"):
        equipment.require_gated((gate,), SimpleNamespace(plugins=(plugin,)))
    said = equipment.SendGate(
        "made", ("made.change.v1",), lambda *a: "", reads=("made.forgotten.v1",)
    )
    equipment.require_gated((said,), SimpleNamespace(plugins=(plugin,)))
