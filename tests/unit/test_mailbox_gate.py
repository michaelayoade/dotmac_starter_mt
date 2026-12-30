"""D-2614: the mail server is asked only what "Make work mailboxes" allows, and an
application with People starts where the real Mailcow connector is installed. The
walk with the real integrator is tests/scenarios/test_joiner_mailbox.py. Written
new, not run."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_connector_mailcow import PLUGIN
from dotmac_integration import equipment
from dotmac_kernel import module_choice
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_people import mailbox_link

ROOT = Path(__file__).resolve().parents[2]
TENANT = uuid4()


def _started(*asked: str) -> subprocess.CompletedProcess[str]:
    paths = [str(ROOT), *(str(p) for p in (ROOT / "packages").glob("*/src"))]
    address = "postgresql+psycopg://x:x@127.0.0.1:1/x"
    return subprocess.run(  # noqa: S603 - this interpreter on a file of this tree
        [sys.executable, str(ROOT / "tests" / "composition_mailbox.py"), *asked],
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(paths),
            "DATABASE_URL": address,
            "PLATFORM_DATABASE_URL": address,
            "TRUSTED_PROXY_NETWORKS": "192.0.2.1/32",
        },
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("asked", "can"),
    [((), "yes"), (("--no-links",), "no"), (("--off",), "yes")],
    ids=["with the mailbox link", "without it, as the ERP", "People switched off"],
)
def test_it_starts_with_the_real_connector(asked: tuple[str, ...], can: str) -> None:
    done = _started(*asked)
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    assert f"starts; a mailbox can be asked for: {can}" in done.stdout


def test_with_the_gate_taken_out_it_does_not_start() -> None:
    done = _started("--no-gate")
    assert done.returncode == 1
    assert "UngatedSend: sends to equipment with no gate: mail.account.v1" in (
        done.stdout
    )


@pytest.fixture
def switch(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The integrator's own question, put to the gates the mailbox link gives. Only
    the reading of the setting is stood in."""
    said = SimpleNamespace(on=False)

    def resolve(_db: object, spec: object, *, tenant_id: UUID) -> object:
        assert spec is mailbox_link.MAKE and tenant_id == TENANT
        return said.on

    given = tuple(
        one.entry
        for one in mailbox_link.module.contributions
        if one.point == equipment.GATE_POINT
    )
    assert len(given) == 1
    monkeypatch.setattr(
        mailbox_link, "resolve", stand_in(mailbox_link.resolve, resolve)
    )
    monkeypatch.setattr(equipment, "active_contributions", lambda point: given)
    return said


def _why(operation: str, capability: str = "", mark: str = "") -> str:
    # what the connector itself declares, not a name written here
    (declared,) = PLUGIN.manifest.capabilities
    return equipment.why_not(
        None,  # type: ignore[arg-type]
        TENANT,
        "Made-up mail server",
        capability or declared.capability_id,
        f"{mark or 'dotmac-' + uuid4().hex}:{operation}:0",
    )


def test_the_switch_decides_and_is_off_at_the_start(switch: SimpleNamespace) -> None:
    assert mailbox_link.MAKE.default is False
    for operation in ("make", "first_password"):
        assert _why(operation) == mailbox_link.OFF
        switch.on = True
        assert _why(operation) == ""
        switch.on = False


def test_closing_is_never_held_back(
    switch: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _why("suspend") == ""
    monkeypatch.setattr(module_choice, "_applied", {"people"})
    assert _why("suspend") == ""


@pytest.mark.parametrize("off", ["people", "integration", "access_link", "party"])
def test_nothing_is_made_for_a_module_that_is_off(
    switch: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, off: str
) -> None:
    switch.on = True
    monkeypatch.setattr(module_choice, "_applied", {off})
    assert _why("make") == _why("first_password") == mailbox_link.OFF


def test_what_no_mailbox_asked_for_is_refused(switch: SimpleNamespace) -> None:
    switch.on = True
    assert _why("delete") == mailbox_link.UNKNOWN
    assert _why("make", mark="somebody") == mailbox_link.UNKNOWN
    # a contract this gate does not answer for has none
    assert _why("make", capability="made.up.change.v1") == equipment.NO_GATE


def test_a_switch_that_cannot_be_read_is_a_no(
    switch: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_db: object, _spec: object, *, tenant_id: UUID) -> object:
        raise RuntimeError("no answer")

    monkeypatch.setattr(mailbox_link, "resolve", broken)
    assert _why("make") == equipment.FAILED
    assert _why("suspend") == ""


def test_the_command_a_mailbox_sends_is_the_one_the_gate_reads(
    switch: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gate reads the operation from the command's own name."""
    sent: list[str] = []

    class Carrier:
        def send(self, *given: object) -> str:
            sent.append(str(given[6]))
            return "made-up"

    monkeypatch.setattr(mailbox_link, "IntegratorCarrier", Carrier)
    row = SimpleNamespace(id=uuid4(), tenant_id=TENANT, address="a@b.test", attempt=3)
    switch.on = True
    for operation in ("make", "first_password", "suspend"):
        mailbox_link._send(None, row, "Made-up mail server", operation)  # type: ignore[arg-type]
        assert (
            mailbox_link.may_send(
                None,  # type: ignore[arg-type]
                TENANT,
                "Made-up mail server",
                mailbox_link.CAPABILITY,
                sent[-1],
            )
            == ""
        )
    assert len(sent) == 3
