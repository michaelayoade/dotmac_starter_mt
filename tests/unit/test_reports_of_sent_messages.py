"""What is said about a message after it was handed over."""

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_connector_smtp.zeptomail import PLUGIN
from dotmac_integration import messages
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_template_studio import notice_service


def _state(
    monkeypatch: pytest.MonkeyPatch,
    latest: str,
    *,
    dispatch: str = "sent",
    came_back: bool = False,
) -> str:
    row = SimpleNamespace(dispatch_id=uuid4(), status="queued")
    db: Any = SimpleNamespace(scalars=lambda q: [row], scalar=lambda q: dispatch)
    monkeypatch.setattr(
        notice_service,
        "latest_receipt_for_dispatch",
        stand_in(
            notice_service.latest_receipt_for_dispatch,
            lambda *a, **k: SimpleNamespace(status=latest, response_code=None),
        ),
    )
    monkeypatch.setattr(
        notice_service,
        "_bounced",
        stand_in(notice_service._bounced, lambda *a: came_back),
    )
    return notice_service.message_state(db, uuid4(), "made.up", "key")


def test_a_bounced_message_does_not_read_as_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _state(monkeypatch, "bounced") == "bounced"


@pytest.mark.parametrize("latest", ["accepted", "delivered", "complaint"])
def test_a_bounce_counts_over_what_was_said_later(
    monkeypatch: pytest.MonkeyPatch, latest: str
) -> None:
    assert _state(monkeypatch, latest, came_back=True) == "bounced"


def test_one_who_complains_has_the_message(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _state(monkeypatch, "complaint") == "delivered"


@pytest.mark.parametrize(
    ("reports_of", "counted"),
    [
        ("smtp.example.test", ["same", "same in capitals"]),
        ("other.example.test", ["another"]),
        ("", []),
    ],
)
def test_one_providers_report_speaks_only_for_its_own_servers_messages(
    monkeypatch: pytest.MonkeyPatch, reports_of: str, counted: list[str]
) -> None:
    hosts = {
        "same": "smtp.example.test",
        "same in capitals": "SMTP.example.test",
        "another": "other.example.test",
        "none said": "",
    }
    reporting = uuid4()
    settings = {reporting: {"server": reports_of}} | {
        name: {"host": host} for name, host in hosts.items()
    }
    monkeypatch.setattr(
        messages,
        "_config_of",
        lambda db, tenant_id, installation_id: settings[installation_id],
    )
    db: Any = SimpleNamespace(scalars=lambda q: SimpleNamespace(all=lambda: [*hosts]))
    column: Any = SimpleNamespace(in_=lambda ids: list(ids))
    receipt = SimpleNamespace(tenant_id=uuid4(), installation_id=reporting)

    assert messages._senders_of(db, PLUGIN, receipt)(column) == counted
