"""A duty's own file: sending by itself needs a layout and one address, and is
off unless said."""

from __future__ import annotations

import uuid
from datetime import date
from types import SimpleNamespace

import pytest
from dotmac_compliance_reporting import duty_file
from dotmac_kernel import channels

SOURCE = "a.return a.lines"


class Maker:
    def choices(self, db: object, tenant: object, person: object) -> list:
        return [(SOURCE, "Return")]

    def address(self, text: str) -> str:
        return text if "@" in text else ""


def _set(
    monkeypatch: pytest.MonkeyPatch, *, mail: bool = True, **said: object
) -> SimpleNamespace:
    duty = SimpleNamespace(send_by_itself=False, send_since=None)
    db = SimpleNamespace(scalar=lambda query: duty, flush=lambda: None)
    monkeypatch.setattr(duty_file, "_maker", Maker)
    asked = ("email", "report")
    monkeypatch.setattr(
        channels, "would_send", lambda db, tenant, *what: mail and what == asked
    )
    given = {
        "source": SOURCE,
        "send_to": "",
        "by_itself": False,
        **said,
    }
    duty_file.set_file(
        db,
        tenant_id=uuid.uuid4(),
        actor_id=uuid.uuid4(),
        duty_id=uuid.uuid4(),
        today=date(2026, 3, 2),
        **given,
    )
    return duty


def test_it_is_off_unless_said(monkeypatch: pytest.MonkeyPatch) -> None:
    duty = _set(monkeypatch)
    assert duty.send_by_itself is False
    assert (duty.file_layout, duty.file_data) == ("a.return", "a.lines")
    assert duty.file_since == date(2026, 3, 2)


@pytest.mark.parametrize(
    "said",
    [
        {"by_itself": True},
        {"source": "", "send_to": "a@example.test", "by_itself": True},
        {"send_to": "nobody"},
        {"source": "other data"},
        {"days": 400},
    ],
)
def test_what_is_refused(
    monkeypatch: pytest.MonkeyPatch, said: dict[str, object]
) -> None:
    with pytest.raises(duty_file.FileRefused):
        _set(monkeypatch, **said)


def test_it_may_be_switched_on(monkeypatch: pytest.MonkeyPatch) -> None:
    duty = _set(monkeypatch, send_to="a@example.test", by_itself=True, days=5)
    assert (duty.send_by_itself, duty.send_to) == (True, "a@example.test")


def test_without_a_mail_connection_it_says_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(duty_file.FileRefused, match=duty_file.NO_CONNECTION):
        _set(
            monkeypatch,
            mail=False,
            send_to="a@example.test",
            by_itself=True,
            days=5,
        )
