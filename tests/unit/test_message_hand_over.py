"""The road a queued message takes, for connectors that need the connection's own
settings, and for files a channel cannot carry."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_connector_meta_social.plugin import PLUGIN as META
from dotmac_integration import messages, tasks
from dotmac_kernel.testing.stand_ins import stand_in


def _road(monkeypatch: pytest.MonkeyPatch, attachments: tuple) -> dict:
    seen: dict = {}
    message = SimpleNamespace(
        dispatch_id=uuid4(),
        channel="instagram_dm",
        address="9",
        category="reply",
        connection=None,
        template=None,
        subject=None,
        text="hello",
        html=None,
        headers={},
        attachments=attachments,
        request_fingerprint="f",
    )
    binding = SimpleNamespace(id=uuid4(), installation_id=uuid4())
    monkeypatch.setattr(
        messages,
        "load_for_sending",
        stand_in(
            messages.load_for_sending, lambda *a: SimpleNamespace(message=message)
        ),
    )
    monkeypatch.setattr(messages.consent, "suppression_reason", lambda *a, **k: None)
    monkeypatch.setattr(
        messages, "_sender", stand_in(messages._sender, lambda *a: (binding, META))
    )
    monkeypatch.setattr(
        messages, "_chosen", stand_in(messages._chosen, lambda *a: None)
    )
    monkeypatch.setattr(
        messages,
        "_config_of",
        stand_in(messages._config_of, lambda *a: {"instagram_account_id": "ig1"}),
    )
    monkeypatch.setattr(
        messages,
        "enqueue_delivery",
        lambda db, **k: (seen.update(k) or SimpleNamespace(id=uuid4()), True),
    )
    monkeypatch.setattr(tasks, "queue_delivery", lambda *a, **k: None)
    monkeypatch.setattr(
        messages,
        "record_receipt",
        stand_in(messages.record_receipt, lambda *a, **k: seen.update(refused=k)),
    )
    monkeypatch.setattr(
        messages, "settle_dispatch", stand_in(messages.settle_dispatch, lambda *a: None)
    )
    row = SimpleNamespace(status=messages.DISPATCH_PENDING)
    db = SimpleNamespace(
        execute=lambda q: SimpleNamespace(scalar_one_or_none=lambda: row)
    )
    event = SimpleNamespace(
        tenant_id=uuid4(), payload={"dispatch_id": str(message.dispatch_id)}
    )
    messages.hand_over(event, db)
    return seen


def test_a_reply_is_queued_from_the_connections_own_account(monkeypatch) -> None:
    queued = _road(monkeypatch, ())["command"]
    assert queued["params"]["provider_account_id"] == "ig1"


def test_a_file_the_channel_cannot_carry_refuses_the_message(monkeypatch) -> None:
    file = SimpleNamespace(kind="k", ref="r", filename="a.pdf", content_type="x")
    seen = _road(monkeypatch, (file,))
    assert "command" not in seen
    assert seen["refused"]["response_code"] == "files_not_carried"


def test_a_message_given_up_is_marked_not_sent_with_why(monkeypatch) -> None:
    message = SimpleNamespace(
        channel="sms",
        address="9",
        category="notice",
        connection=None,
        request_fingerprint="f",
    )
    seen: dict = {}
    monkeypatch.setattr(
        messages,
        "load_dispatch",
        stand_in(messages.load_dispatch, lambda *a: SimpleNamespace(message=message)),
    )
    monkeypatch.setattr(
        messages,
        "settle_dispatch",
        stand_in(
            messages.settle_dispatch, lambda *a: seen.update(settled=a[-1]) or True
        ),
    )
    monkeypatch.setattr(
        messages, "_sender", stand_in(messages._sender, lambda *a: None)
    )
    monkeypatch.setattr(
        messages,
        "record_receipt",
        stand_in(messages.record_receipt, lambda *a, **k: seen.update(k)),
    )
    event = SimpleNamespace(tenant_id=uuid4(), payload={"dispatch_id": str(uuid4())})
    messages.gave_up(event, None)
    assert seen["settled"] == messages.DISPATCH_DEAD
    assert seen["response_code"] == "no_connection"
