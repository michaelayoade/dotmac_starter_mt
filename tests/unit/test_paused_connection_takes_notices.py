"""A paused connection still takes signed notices about money (D-655)."""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_integration import ingress


def _installed(state: str, reason: str | None) -> SimpleNamespace:
    return SimpleNamespace(state=state, state_reason=reason)


def test_only_a_persons_pause_still_takes_calls() -> None:
    assert ingress._paused(_installed("disabled", "paused"))
    assert not ingress._paused(_installed("disabled", "password_changed"))
    assert not ingress._paused(_installed("retired", "paused"))
    assert not ingress._paused(_installed("quarantined", "paused"))
    assert not ingress._paused(_installed("enabled", None))


def test_a_handshake_is_not_answered_while_paused() -> None:
    assert not ingress._eligible(
        ingress.IngressOperation.HANDSHAKE,
        SimpleNamespace(state="disabled"),
        _installed("disabled", "paused"),
    )


def test_other_messages_stay_refused(monkeypatch) -> None:
    monkeypatch.setattr(ingress, "declared_callbacks", lambda: ())
    prepared = SimpleNamespace(connector_key="x", capability_id="chat.v1")
    registry = SimpleNamespace(plugin=lambda key: SimpleNamespace())
    events = (SimpleNamespace(event_type="chat.v1"),)
    assert not ingress._kept_while_paused(prepared, events, registry)
