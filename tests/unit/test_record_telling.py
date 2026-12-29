"""Telling an outside address: what may go, where it may go, how it is signed.
Not run."""

from __future__ import annotations

import hashlib
import hmac
from types import SimpleNamespace

import dotmac_customers  # noqa: F401  declares the kind
import pytest
from dotmac_connector_webhook import plugin
from dotmac_integration import record_telling
from dotmac_integration.checked_connection import (
    CheckedConnectionError,
    checked_post,
)


def test_only_what_a_module_declared_may_go(monkeypatch) -> None:
    assert record_telling.told("no_such_kind") == {}
    declared = {"customer": {"number": "account_number", "name": "tenant_id"}}
    monkeypatch.setattr(record_telling, "_declarations", lambda: declared)
    # a column that never goes is not offered, whatever is declared
    assert record_telling.told("customer") == {"number": "account_number"}


@pytest.mark.parametrize(
    "what,wanted",
    [({"changed", "status:closed"}, True), ({"changed", "status:open"}, False)],
)
def test_a_move_is_told_only_to_the_state_asked(what, wanted) -> None:
    subscription = SimpleNamespace(on_event="status", to_state="closed")
    assert record_telling._wanted(subscription, what) is wanted


def test_a_private_address_is_refused_unless_bound() -> None:
    def resolve(*args, **kwargs):
        return [(2, 1, 6, "", ("192.168.0.9", 443))]

    def connect(*args, **kwargs):
        raise AssertionError("nothing may be opened")

    with pytest.raises(CheckedConnectionError) as refused:
        checked_post(
            (),
            "receiver.example",
            443,
            path="/",
            headers={},
            body=b"{}",
            timeout=5,
            resolve=resolve,
            connect=connect,
        )
    assert refused.value.code == "target_refused"


def test_the_signature_covers_the_time_and_the_body() -> None:
    expected = hmac.new(b"made-up", b"100.{}", hashlib.sha256).hexdigest()
    assert plugin.signature("made-up", "100", b"{}") == f"v1={expected}"


@pytest.mark.parametrize(
    ("events", "expected"), [(("made",), False), (("changed",), True)]
)
def test_a_schedule_needs_a_kind_that_tells_of_changes(monkeypatch, events, expected):
    table = SimpleNamespace(columns={"updated_at": object()})
    monkeypatch.setattr(record_telling, "kind_named", lambda _code: (None, table))
    monkeypatch.setattr(record_telling, "told_events", lambda _code: events)

    assert record_telling.can_be_scheduled("customer") is expected


@pytest.mark.parametrize(
    ("http", "again"), [(408, True), (409, True), (429, True), (400, False)]
)
def test_a_receiver_that_is_busy_is_told_again(monkeypatch, http, again) -> None:
    monkeypatch.setattr(plugin, "bound_network_targets", lambda config: ())
    send = plugin._Send(post=lambda *a, **k: SimpleNamespace(status=http))
    outcome = send(
        SimpleNamespace(
            secrets={plugin.SIGNING_SECRET: "made-up"},
            config={"address": "https://example.invalid/told"},
            payload={"id": "event-1"},
        )
    )
    wanted = plugin.OutcomeStatus.RETRYABLE if again else plugin.OutcomeStatus.TERMINAL
    assert outcome.status == wanted
