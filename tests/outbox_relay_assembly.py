"""A minimal application for `tests/test_outbox_relay_process_e2e_pg.py`.

Loaded by the relay SUBPROCESS. Handlers leave their evidence as files in
`RELAY_TEST_DIR`, which survives a process that is killed mid-handler.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from dotmac_kernel.api_documentation import api_documentation_policy
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.contributions import EventHandlerSpec
from dotmac_kernel.messaging.handlers import (
    EVENT_HANDLERS_PROVIDER_KEY,
    EventHandler,
    EventHandlerRegistry,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.surface_selection import SELECT_ALL

ECHO = "relay_probe.echo.v1"
SLOW = "relay_probe.slow.v1"
CRASH = "relay_probe.crash.v1"
ORPHAN = "relay_probe.orphan.v1"
# Handled by a function the module declares, not one the application binds.
DECLARED = "relay_probe.declared.v1"
# Consumed by the module's own claimer, never by this relay.
OWN = "relay_probe.own.v1"
CRASH_EXIT = 70


def _mark(name: str) -> None:
    with (Path(os.environ["RELAY_TEST_DIR"]) / name).open("a") as stream:
        stream.write("x\n")


def _echo(event, db) -> None:
    _mark(f"echo-{event.id}")


def _slow(event, db) -> None:
    _mark(f"started-{event.id}")
    release = Path(os.environ["RELAY_TEST_DIR"]) / "release"
    deadline = time.monotonic() + 60
    while not release.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    _mark(f"finished-{event.id}")


def _crash(event, db) -> None:
    _mark(f"crash-{event.id}")
    os._exit(CRASH_EXIT)


def declared(event, db) -> None:
    _mark(f"declared-{event.id}")


def claiming_assembly() -> ProductAssemblySpec:
    """A handler for a type its module claims: the relay must refuse."""
    return assembly(claimed=(ECHO,))


def assembly(claimed: tuple[str, ...] = (OWN,)) -> ProductAssemblySpec:
    registry = EventHandlerRegistry()
    registry.register(ECHO, EventHandler("probe.echo", _echo))
    registry.register(SLOW, EventHandler("probe.slow", _slow))
    registry.register(CRASH, EventHandler("probe.crash", _crash))
    providers: dict[str, object] = {EVENT_HANDLERS_PROVIDER_KEY: registry}
    return ProductAssemblySpec(
        name="relay-probe",
        api_documentation=api_documentation_policy("development"),
        modules=[
            ModuleManifest(
                code="relay_probe",
                version="1.0.0",
                outbox_event_types=(ECHO, SLOW, CRASH, ORPHAN, OWN, DECLARED),
                job_package="tests",
                event_handlers=(
                    EventHandlerSpec(
                        DECLARED,
                        "relay_probe.declared",
                        "tests.outbox_relay_assembly:declared",
                    ),
                ),
                claimed_event_types=claimed,
            )
        ],
        providers=providers,
        surface_selection=SELECT_ALL,
    )
