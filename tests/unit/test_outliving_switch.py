"""What a module still guards when it is switched off (D-462, D-463): the
guards are declared still asked, and a guard must say it."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import module_choice
from dotmac_kernel.contributions import (
    Absence,
    Check,
    ContributionError,
    ExtensionPoint,
)
from dotmac_network_control import tasks
from dotmac_network_control.manifest import module as control
from dotmac_network_inventory.manifest import module as inventory
from dotmac_pon_access.manifest import module as pon


@pytest.mark.parametrize(
    ("manifest", "point"),
    [
        (pon, "pon_access.hand_over"),
        (pon, "pon_access.may_hand_out"),
        (control, "network_control.may_send"),
        (inventory, "network_inventory.port_use"),
    ],
)
def test_the_guard_is_asked_while_its_module_is_off(manifest, point) -> None:
    [held] = [p for p in manifest.extension_points if p.name == point]
    assert held.absent is Absence.STILL_ASKED


def test_a_guard_without_the_word_does_not_start() -> None:
    with pytest.raises(ContributionError, match="what absent is"):
        ExtensionPoint("made_up.guard", Check)


def test_a_device_is_taken_off_service_and_received_with_control_off(
    monkeypatch,
) -> None:
    monkeypatch.setattr(module_choice, "_off_schemas", {"mod_netctrl"})
    monkeypatch.setattr(
        module_choice, "_off_modules", {"network_control": "mod_netctrl"}
    )
    asked: list[bool] = []

    def record(*args, **kwargs) -> None:
        asked.append(module_choice.switched_off("mod_netctrl"))

    monkeypatch.setattr(tasks.desired, "release", record)
    monkeypatch.setattr(tasks.desired, "receive", record)
    db = SimpleNamespace(flush=lambda: None)
    tasks.HandOver().release(db, uuid4(), "made-up", "service-1", None)
    tasks.HandOver().receive(db, uuid4(), "made-up", None)
    # its own new rows are allowed here, and only here
    assert asked == [False, False]
    assert module_choice.switched_off("mod_netctrl")
